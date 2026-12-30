"""
Phase 1 Proctoring Location & Consent Retention Service
───────────────────────────────────────────────────────
Minimal, idempotent cleanup for expired location coordinates and consent metadata:
- Purges precise coordinates, accuracy, drift, and location_history from expired
  ProctoringRecording rows (marks recording_status='deleted', deletion_reason='retention_expired').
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
from django.utils import timezone

from api.models import AdminAuditLog, ProctoringConsent, ProctoringRecording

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
) -> Dict[str, object]:
    """
    Delete expired location data from ProctoringRecording and irreversibly
    anonymize expired PII metadata from ProctoringConsent.
    Safe to run repeatedly (idempotent).
    """
    run_at = now or timezone.now()
    default_days = max(1, int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)))

    # 1. Expired recordings not yet purged
    expired_recordings_qs = ProctoringRecording.objects.filter(
        deleted_at__isnull=True,
        retention_expires_at__isnull=False,
        retention_expires_at__lte=run_at,
    )
    expired_recordings = list(expired_recordings_qs)
    expired_attempt_ids = {rec.attempt_id for rec in expired_recordings}

    # 2. Consents belonging to expired recordings OR older than their disclosed retention_days
    consents_to_anonymize = []
    candidate_consents = ProctoringConsent.objects.all()
    for consent in candidate_consents:
        if _is_consent_anonymized(consent):
            continue
        retention_days = _get_consent_retention_days(consent, default_days)
        consent_expired = consent.accepted_at + timedelta(days=retention_days) <= run_at
        if consent.attempt_id in expired_attempt_ids or consent_expired:
            consents_to_anonymize.append((consent, retention_days))

    recordings_purged = len(expired_recordings)
    consents_anonymized = len(consents_to_anonymize)

    if not dry_run and (recordings_purged > 0 or consents_anonymized > 0):
        with transaction.atomic():
            for rec in expired_recordings:
                rec.initial_lat = None
                rec.initial_lng = None
                rec.initial_accuracy_m = None
                rec.latest_lat = None
                rec.latest_lng = None
                rec.latest_accuracy_m = None
                rec.location_drift_m = None
                rec.location_history = []
                rec.browser_info = {}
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
                        "browser_info",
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
    }
    logger.info(
        "Proctoring retention cleanup finished (dry_run=%s, recordings_purged=%d, consents_anonymized=%d)",
        dry_run,
        recordings_purged,
        consents_anonymized,
    )
    return summary
