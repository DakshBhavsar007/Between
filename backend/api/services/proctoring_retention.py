"""
Phase 1 & Phase 3K Proctoring Evidence, Location & Consent Retention Service
────────────────────────────────────────────────────────────────────────────
Minimal, idempotent cleanup for expired media chunks, location samples/coordinates,
and consent PII metadata:
- Deletes stored media chunk objects via the configured proctoring storage backend
  and clears ProctoringRecordingChunk.object_key (marking upload_status='missing',
  error_message='retention_expired') while preserving non-PII audit metadata
  (size_bytes, chunk_index, media_kind). Storage deletion failures log a sanitized
  warning without aborting DB anonymization.
- Deletes ProctoringLocationSample rows belonging to expired recordings OR older
  than the configured retention window (captured_at + retention_days <= run_at).
- Purges precise coordinates, accuracy, drift, location_history, browser_info, and
  object-key pointers from expired ProctoringRecording rows (marks
  recording_status='deleted', deletion_reason='retention_expired').
- Anonymizes expired ProctoringConsent PII metadata (ip_address, user_agent,
  accommodation_note, policy_snapshot details) while preserving minimal non-PII
  consent compliance flags (policy_version, location_mode, accepted_at).
- NEVER deletes assessment results, ApplicantRoundAttempt scores/answers,
  Candidate rows, Session rows, or AdminAuditLog history.
- Completely idempotent and safe to retry (dry-run mode supported).
"""

from datetime import timedelta
import logging
from typing import Dict, Optional

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from api.models import (
    AdminAuditLog,
    ProctoringConsent,
    ProctoringEvent,
    ProctoringLocationSample,
    ProctoringRecording,
    ProctoringRecordingChunk,
)
from api.services.proctoring_storage import (
    ProctoringStorageBackend,
    StorageNotConfiguredError,
    StorageValidationError,
    get_proctoring_storage,
)

logger = logging.getLogger(__name__)


def _get_consent_retention_days(consent: ProctoringConsent, default_days: int) -> int:
    snapshot = consent.policy_snapshot if isinstance(consent.policy_snapshot, dict) else {}
    raw_days = snapshot.get("retention_days")
    if isinstance(raw_days, int) and raw_days > 0:
        return raw_days
    return default_days


def _is_consent_anonymized(consent: ProctoringConsent) -> bool:
    snapshot = consent.policy_snapshot if isinstance(consent.policy_snapshot, dict) else {}
    return bool(snapshot.get("retention_anonymized"))


def purge_expired_proctoring_location_data(
    now=None,
    dry_run: bool = False,
    actor_email: str = "system",
    storage: Optional[ProctoringStorageBackend] = None,
) -> Dict[str, object]:
    """
    Delete expired media chunk objects, periodic location samples, and recording
    location metadata, and irreversibly anonymize expired PII metadata from
    ProctoringConsent. Safe to run repeatedly (idempotent).
    """
    run_at = now or timezone.now()
    default_days = max(1, int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)))
    sample_cutoff = run_at - timedelta(days=default_days)

    # 1. Expired recordings not yet purged
    expired_recordings_qs = ProctoringRecording.objects.filter(
        deleted_at__isnull=True,
        retention_expires_at__isnull=False,
        retention_expires_at__lte=run_at,
    )
    expired_recordings = list(expired_recordings_qs)
    expired_recording_ids = {rec.id for rec in expired_recordings}
    expired_attempt_ids = {rec.attempt_id for rec in expired_recordings}

    # 2. Consents belonging to expired recordings OR older than their disclosed retention_days
    consents_to_anonymize = []
    for consent in ProctoringConsent.objects.all().iterator(chunk_size=200):
        if _is_consent_anonymized(consent):
            continue
        retention_days = _get_consent_retention_days(consent, default_days)
        consent_expired = consent.accepted_at + timedelta(days=retention_days) <= run_at
        if consent.attempt_id in expired_attempt_ids or consent_expired:
            consents_to_anonymize.append((consent, retention_days))

    # 3. Periodic GPS samples belonging to expired recordings OR past retention window
    sample_filter = Q(captured_at__lte=sample_cutoff)
    if expired_recording_ids:
        sample_filter |= Q(recording_id__in=expired_recording_ids)
    if expired_attempt_ids:
        sample_filter |= Q(attempt_id__in=expired_attempt_ids)
    expired_samples_qs = ProctoringLocationSample.objects.filter(sample_filter)
    location_samples_purged = expired_samples_qs.count()

    # 4. Media chunks on expired (or previously retention-expired) recordings with non-empty object keys
    chunk_filter = Q(recording__deleted_at__isnull=False, recording__deletion_reason="retention_expired")
    if expired_recording_ids:
        chunk_filter |= Q(recording_id__in=expired_recording_ids)
    chunks_to_purge = list(
        ProctoringRecordingChunk.objects.filter(chunk_filter).exclude(object_key="")
    )

    # 5. ProctoringEvent rows on expired recordings that still contain snapshot_object_key
    event_snapshot_filter = Q(
        recording__deleted_at__isnull=False,
        recording__deletion_reason="retention_expired",
    )
    if expired_recording_ids:
        event_snapshot_filter |= Q(recording_id__in=expired_recording_ids)
    if expired_attempt_ids:
        event_snapshot_filter |= Q(attempt_id__in=expired_attempt_ids)
    expired_event_snapshots_qs = ProctoringEvent.objects.filter(event_snapshot_filter).exclude(
        snapshot_object_key=""
    )
    event_snapshots_cleared = expired_event_snapshots_qs.count()

    recordings_purged = len(expired_recordings)
    consents_anonymized = len(consents_to_anonymize)
    chunks_deleted = 0
    storage_delete_errors = 0
    deleted_chunk_ids = set()

    if dry_run:
        chunks_deleted = len(chunks_to_purge)
    elif (
        recordings_purged > 0
        or consents_anonymized > 0
        or location_samples_purged > 0
        or len(chunks_to_purge) > 0
        or event_snapshots_cleared > 0
    ):
        # Delete external storage objects before opening the DB transaction so
        # slow/failing object-storage I/O never blocks or aborts DB anonymization.
        # Only clear chunk.object_key when deletion succeeds so failed deletes
        # remain retryable on subsequent cleanup runs (no permanent orphan leak).
        if chunks_to_purge:
            backend = storage if storage is not None else get_proctoring_storage()
            for chunk in chunks_to_purge:
                try:
                    backend.delete_object(chunk.object_key)
                    deleted_chunk_ids.add(chunk.id)
                    chunks_deleted += 1
                except (StorageNotConfiguredError, StorageValidationError, OSError, Exception) as exc:
                    storage_delete_errors += 1
                    logger.warning(
                        "Failed to delete expired proctoring chunk object (chunk_id=%s, error_type=%s)",
                        chunk.id,
                        type(exc).__name__,
                    )

        with transaction.atomic():
            if location_samples_purged > 0:
                location_samples_purged = expired_samples_qs.delete()[0]

            if event_snapshots_cleared > 0:
                event_snapshots_cleared = expired_event_snapshots_qs.update(snapshot_object_key="")

            for chunk in chunks_to_purge:
                if chunk.id in deleted_chunk_ids:
                    chunk.object_key = ""
                    chunk.upload_status = "missing"
                    chunk.error_message = "retention_expired"
                    chunk.save(update_fields=["object_key", "upload_status", "error_message"])
                else:
                    # Keep object_key intact so future cleanup runs retry deletion.
                    chunk.error_message = "retention_delete_retry_pending"
                    chunk.save(update_fields=["error_message"])

            for rec in expired_recordings:
                rec.initial_lat = None
                rec.initial_lng = None
                rec.initial_accuracy_m = None
                rec.latest_lat = None
                rec.latest_lng = None
                rec.latest_accuracy_m = None
                rec.location_drift_m = None
                rec.location_history = []
                rec.location_samples_count = 0
                rec.browser_info = {}
                rec.object_prefix = ""
                rec.manifest_key = ""
                rec.assembled_object_key = ""
                rec.recording_status = "deleted"
                rec.deleted_at = run_at
                rec.deletion_reason = "retention_expired"
                rec.save(
                    update_fields=[
                        "initial_lat",
                        "initial_lng",
                        "initial_accuracy_m",
                        "latest_lat",
                        "latest_lng",
                        "latest_accuracy_m",
                        "location_drift_m",
                        "location_history",
                        "location_samples_count",
                        "browser_info",
                        "object_prefix",
                        "manifest_key",
                        "assembled_object_key",
                        "recording_status",
                        "deleted_at",
                        "deletion_reason",
                        "updated_at",
                    ]
                )

            for consent, retention_days in consents_to_anonymize:
                consent.ip_address = ""
                consent.user_agent = ""
                consent.accommodation_note = ""
                consent.location_purpose = ""
                consent.policy_snapshot = {
                    "retention_anonymized": True,
                    "anonymized_at": run_at.isoformat(),
                    "policy_version": consent.policy_version,
                    "retention_days": retention_days,
                }
                consent.save(
                    update_fields=[
                        "ip_address",
                        "user_agent",
                        "accommodation_note",
                        "location_purpose",
                        "policy_snapshot",
                    ]
                )

            AdminAuditLog.objects.create(
                admin_email=actor_email,
                admin_role="system",
                action="proctoring_retention_cleanup",
                target_type="proctoring_retention",
                target_id="",
                details={
                    "recordings_purged": recordings_purged,
                    "consents_anonymized": consents_anonymized,
                    "location_samples_purged": location_samples_purged,
                    "chunks_deleted": chunks_deleted,
                    "event_snapshots_cleared": event_snapshots_cleared,
                    "storage_delete_errors": storage_delete_errors,
                    "dry_run": False,
                },
                ip_address="",
            )

    summary = {
        "run_at": run_at.isoformat(),
        "dry_run": bool(dry_run),
        "default_retention_days": default_days,
        "recordings_purged": recordings_purged,
        "consents_anonymized": consents_anonymized,
        "location_samples_purged": location_samples_purged,
        "chunks_deleted": chunks_deleted,
        "event_snapshots_cleared": event_snapshots_cleared,
        "storage_delete_errors": storage_delete_errors,
    }
    logger.info(
        "Proctoring retention cleanup finished "
        "(dry_run=%s, recordings_purged=%d, consents_anonymized=%d, "
        "location_samples_purged=%d, chunks_deleted=%d, event_snapshots_cleared=%d, storage_delete_errors=%d)",
        dry_run,
        recordings_purged,
        consents_anonymized,
        location_samples_purged,
        chunks_deleted,
        event_snapshots_cleared,
        storage_delete_errors,
    )
    return summary
