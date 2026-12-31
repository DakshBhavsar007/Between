"""
Phase 3K Continuous Proctoring Session, Recording Chunk, Location & Event Service
─────────────────────────────────────────────────────────────────────────────────
Server-authoritative lifecycle and evidence recording for real recruitment rounds:
- Explicit consent verification per media kind (camera, microphone, location).
- Session init/start/complete with honest storage status and track gap verification.
- Separate video & audio chunk uploads routed strictly through proctoring_storage
  (zero raw media bytes stored in PostgreSQL; zero client-supplied object keys).
- Periodic consent-based rounded GPS sampling with Haversine drift computation
  (never logged and never echoed back in candidate API responses).
- Idempotent, allowlisted, sanitized neutral proctoring events.
- Consent withdrawal preserves historical evidence and never alters scores or stage.
"""

from datetime import timedelta
import json
import logging
import math
import re
from typing import Dict, List, Optional, Tuple

from django.db import IntegrityError, models, transaction
from django.utils import timezone

from api.models import (
    LocationMode,
    ProctoringConsent,
    ProctoringEvent,
    ProctoringLocationSample,
    ProctoringRecording,
    ProctoringRecordingChunk,
)
from api.services.proctoring_prerequisites import (
    check_attempt_deadline,
    evaluate_proctoring_prerequisites,
    get_round_policy_snapshot,
    parse_capture_timestamp,
    validate_location_payload,
)
from api.services.proctoring_storage import (
    StorageNotConfiguredError,
    StorageValidationError,
    build_chunk_object_key,
    compute_sha256,
    get_proctoring_storage,
    validate_media_chunk,
    verify_chunk_sha256,
)
from api.services.storage_status import calculate_recording_quota

logger = logging.getLogger(__name__)

ALLOWED_EVENT_TYPES = frozenset({
    "camera_recording_started",
    "camera_recording_stopped",
    "camera_recording_interrupted",
    "camera_disconnected",
    "camera_permission_denied",
    "camera_permission_revoked",
    "mic_recording_started",
    "mic_recording_stopped",
    "mic_recording_interrupted",
    "mic_disconnected",
    "mic_permission_denied",
    "mic_permission_revoked",
    "location_permission_granted",
    "location_permission_denied",
    "location_permission_revoked",
    "location_unavailable",
    "recording_resumed",
    "chunk_upload_failed",
    "chunk_upload_retried",
    "network_interrupted",
    "network_recovered",
    "consent_recorded",
    "consent_withdrawn",
    "session_initialized",
    "session_started",
    "session_finalized",
    "session_incomplete",
    "session_terminated",
    "tab_switch",
    "visibility_hidden",
    "visibility_visible",
    "device_error",
    "recorder_unavailable",
})

# Neutral events a candidate browser client may report directly.
# Server-only lifecycle/consent events MUST be emitted by server code only.
CLIENT_EVENT_TYPES = frozenset({
    "camera_recording_started",
    "camera_recording_stopped",
    "camera_recording_interrupted",
    "camera_disconnected",
    "camera_permission_denied",
    "camera_permission_revoked",
    "mic_recording_started",
    "mic_recording_stopped",
    "mic_recording_interrupted",
    "mic_disconnected",
    "mic_permission_denied",
    "mic_permission_revoked",
    "location_permission_denied",
    "location_permission_revoked",
    "location_unavailable",
    "recording_resumed",
    "chunk_upload_failed",
    "chunk_upload_retried",
    "network_interrupted",
    "network_recovered",
    "tab_switch",
    "visibility_hidden",
    "visibility_visible",
    "device_error",
    "recorder_unavailable",
})

ALLOWED_SEVERITIES = frozenset({"info", "low", "medium", "high"})
SERVER_EVENT_SEVERITY_MAP: Dict[str, str] = {
    "camera_recording_started": "info",
    "camera_recording_stopped": "info",
    "camera_recording_interrupted": "medium",
    "camera_disconnected": "medium",
    "camera_permission_denied": "medium",
    "camera_permission_revoked": "medium",
    "mic_recording_started": "info",
    "mic_recording_stopped": "info",
    "mic_recording_interrupted": "medium",
    "mic_disconnected": "medium",
    "mic_permission_denied": "medium",
    "mic_permission_revoked": "medium",
    "location_permission_granted": "info",
    "location_permission_denied": "medium",
    "location_permission_revoked": "medium",
    "location_unavailable": "medium",
    "recording_resumed": "info",
    "chunk_upload_failed": "medium",
    "chunk_upload_retried": "info",
    "network_interrupted": "low",
    "network_recovered": "info",
    "consent_recorded": "info",
    "consent_withdrawn": "medium",
    "session_initialized": "info",
    "session_started": "info",
    "session_finalized": "info",
    "session_incomplete": "low",
    "session_terminated": "high",
    "tab_switch": "low",
    "visibility_hidden": "low",
    "visibility_visible": "info",
    "device_error": "medium",
    "recorder_unavailable": "medium",
}
ALLOWED_MEDIA_KINDS = frozenset({"video", "audio"})
ALLOWED_LOCATION_SOURCES = frozenset({"browser_geolocation", "initial_verification"})
LOCKED_ATTEMPT_STATUSES = frozenset({"submitted", "completed", "evaluated"})
TERMINAL_SESSION_STATES = frozenset({"completed", "incomplete", "terminated", "withdrawn"})
PERSISTED_STORAGE_BACKENDS = frozenset({"r2", "local_dev", "none"})

MAX_CHUNK_INDEX = 10000
MAX_CHUNK_DURATION_MS = 600_000
MAX_EVENT_DURATION_MS = 86_400_000
MAX_EVENT_DETAILS_BYTES = 4096
MAX_BROWSER_INFO_BYTES = 2048
MAX_IDEMPOTENCY_KEY_LEN = 128
FLUSH_GRACE_SECONDS = 120
DEADLINE_GRACE_SECONDS = 120

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

FORBIDDEN_DETAIL_KEYS = frozenset({
    "latitude",
    "lat",
    "longitude",
    "lng",
    "lon",
    "initial_lat",
    "initial_lng",
    "latest_lat",
    "latest_lng",
    "coordinates",
    "coords",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "jwt",
    "secret",
    "secret_key",
    "api_key",
    "password",
    "authorization",
    "cookie",
    "session_key",
    "raw_bytes",
    "bytes",
    "file",
    "content",
    "object_key",
    "object_prefix",
    "signed_url",
    "presigned_url",
    "r2_secret_access_key",
    "r2_access_key_id",
    "aws_secret_access_key",
})
_FORBIDDEN_KEY_SUBSTRINGS = (
    "secret",
    "password",
    "raw_bytes",
    "access_key",
    "latitude",
    "longitude",
)
_ALLOWED_BROWSER_KEYS = frozenset({
    "user_agent",
    "platform",
    "media_recorder_supported",
    "supported_mime_types",
})


class ProctoringServiceError(Exception):
    """Structured domain error mapped cleanly to sanitized HTTP JSON responses."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "proctoring_error",
        data: Optional[dict] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.data = data if isinstance(data, dict) else {}


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance between two lat/lng points in meters."""
    earth_radius_m = 6371000.0
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlambda = math.radians(float(lng2) - float(lng1))
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(earth_radius_m * c, 2)


def _is_forbidden_key(key: str) -> bool:
    low = key.strip().lower()
    if low in FORBIDDEN_DETAIL_KEYS:
        return True
    return any(sub in low for sub in _FORBIDDEN_KEY_SUBSTRINGS)


def _sanitize_value(value, depth: int = 0):
    if depth > 4:
        return "[truncated]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:256]
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        cleaned: Dict[str, object] = {}
        for k, v in value.items():
            key_str = str(k)[:64]
            if _is_forbidden_key(key_str):
                continue
            cleaned[key_str] = _sanitize_value(v, depth + 1)
            if len(cleaned) >= 25:
                break
        return cleaned
    return str(value)[:128]


def sanitize_event_details(details) -> Dict[str, object]:
    """Strip forbidden sensitive keys and cap serialized JSON to <= 4 KB."""
    if not isinstance(details, dict):
        return {}
    cleaned = _sanitize_value(details, depth=0)
    if not isinstance(cleaned, dict):
        return {}

    encoded = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) <= MAX_EVENT_DETAILS_BYTES:
        return cleaned

    # Iteratively drop keys until serialized size fits within 4 KB.
    trimmed: Dict[str, object] = {}
    for k, v in cleaned.items():
        candidate = dict(trimmed)
        candidate[k] = v
        size = len(json.dumps(candidate, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        if size <= MAX_EVENT_DETAILS_BYTES - 32:
            trimmed = candidate
        else:
            break
    trimmed["truncated"] = True
    final_encoded = json.dumps(trimmed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(final_encoded) > MAX_EVENT_DETAILS_BYTES:
        return {"truncated": True}
    return trimmed


def sanitize_browser_info(raw) -> Dict[str, object]:
    """Allowlist minimal non-sensitive browser capability metadata."""
    if not isinstance(raw, dict):
        return {}
    cleaned: Dict[str, object] = {}
    if "user_agent" in raw and raw["user_agent"] is not None:
        cleaned["user_agent"] = str(raw["user_agent"]).strip()[:300]
    if "platform" in raw and raw["platform"] is not None:
        cleaned["platform"] = str(raw["platform"]).strip()[:100]
    if "media_recorder_supported" in raw:
        cleaned["media_recorder_supported"] = bool(raw["media_recorder_supported"])
    if isinstance(raw.get("supported_mime_types"), list):
        mimes = []
        for item in raw["supported_mime_types"][:12]:
            if isinstance(item, str) and item.strip():
                mimes.append(item.strip()[:80])
        cleaned["supported_mime_types"] = mimes

    # Drop keys not in allowlist (defensive guard).
    cleaned = {k: v for k, v in cleaned.items() if k in _ALLOWED_BROWSER_KEYS}
    encoded = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_BROWSER_INFO_BYTES and isinstance(cleaned.get("supported_mime_types"), list):
        while cleaned["supported_mime_types"]:
            cleaned["supported_mime_types"].pop()
            encoded = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if len(encoded) <= MAX_BROWSER_INFO_BYTES:
                break
    if len(encoded) > MAX_BROWSER_INFO_BYTES:
        cleaned.pop("user_agent", None)
    return cleaned


def _normalize_idempotency_key(raw_key) -> Optional[str]:
    if raw_key is None:
        return None
    if not isinstance(raw_key, str):
        raise ProctoringServiceError("Invalid idempotency key.", 400, "invalid_idempotency_key")
    clean = raw_key.strip()
    if not clean:
        return None
    if len(clean) > MAX_IDEMPOTENCY_KEY_LEN:
        raise ProctoringServiceError(
            "Idempotency key exceeds maximum length.", 400, "invalid_idempotency_key"
        )
    return clean


def _parse_bounded_int(value, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or value is None:
        raise ProctoringServiceError(f"Invalid {field_name}.", 400, f"invalid_{field_name}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        parsed = int(value.strip())
    elif isinstance(value, float):
        raise ProctoringServiceError(f"Invalid {field_name}.", 400, f"invalid_{field_name}")
    else:
        raise ProctoringServiceError(f"Invalid {field_name}.", 400, f"invalid_{field_name}")
    if parsed < minimum or parsed > maximum:
        raise ProctoringServiceError(
            f"{field_name} must be between {minimum} and {maximum}.",
            400,
            f"invalid_{field_name}",
        )
    return parsed


def _assert_attempt_ownership(attempt, candidate) -> None:
    if attempt is None or candidate is None or attempt.candidate_id != candidate.id:
        raise ProctoringServiceError("Forbidden.", 403, "forbidden")


def _is_attempt_locked(attempt) -> bool:
    return attempt.locked_at is not None or attempt.status in LOCKED_ATTEMPT_STATUSES


def _is_attempt_expired(attempt, now=None, grace_seconds: int = DEADLINE_GRACE_SECONDS) -> bool:
    check_at = now or timezone.now()
    round_grace = max(0, int(getattr(getattr(attempt, "round", None), "late_grace_seconds", 0) or 0))
    extra_grace = max(0, int(grace_seconds or 0) - round_grace)
    expired, _ = check_attempt_deadline(attempt, now=check_at, extra_grace_seconds=extra_grace)
    return expired


def _get_active_consent(attempt) -> Optional[ProctoringConsent]:
    return (
        ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=True)
        .order_by("-accepted_at")
        .first()
    )


def _has_withdrawn_consent_only(attempt) -> bool:
    has_active = ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=True).exists()
    if has_active:
        return False
    return ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=False).exists()


def _require_active_consent(attempt) -> ProctoringConsent:
    active = _get_active_consent(attempt)
    if active is None:
        if _has_withdrawn_consent_only(attempt):
            raise ProctoringServiceError(
                "Proctoring consent has been withdrawn for this attempt.",
                403,
                "consent_withdrawn",
            )
        raise ProctoringServiceError(
            "Active proctoring consent is required.",
            403,
            "consent_required",
        )
    return active


def _require_consent_for_policy(attempt, snapshot: dict) -> ProctoringConsent:
    active = _require_active_consent(attempt)
    if snapshot["require_camera"] and not active.consent_camera:
        raise ProctoringServiceError(
            "Camera consent is required for this round.", 403, "camera_consent_required"
        )
    if snapshot["require_microphone"] and not active.consent_microphone:
        raise ProctoringServiceError(
            "Microphone consent is required for this round.", 403, "microphone_consent_required"
        )
    requires_gps = snapshot["location_mode"] == LocationMode.REQUIRED_GPS.value and not snapshot["location_waived"]
    if requires_gps and not active.consent_location:
        raise ProctoringServiceError(
            "Location consent is required for this round.", 403, "location_consent_required"
        )
    return active


def _safe_persisted_storage_backend(backend_name: str) -> str:
    return backend_name if backend_name in PERSISTED_STORAGE_BACKENDS else "none"


def _compute_quota_for_attempt(attempt, candidate, snapshot: dict) -> Dict[str, object]:
    duration_minutes = max(1, int(getattr(attempt.round, "time_limit_minutes", 30) or 30))
    accommodations = getattr(candidate, "accommodations", None)
    raw_extra = accommodations.get("extra_time_percent", 0) if isinstance(accommodations, dict) else 0
    try:
        extra_time_percent = max(0.0, float(raw_extra or 0.0))
        if not math.isfinite(extra_time_percent):
            extra_time_percent = 0.0
    except (TypeError, ValueError):
        extra_time_percent = 0.0
    quota = calculate_recording_quota(
        duration_minutes=duration_minutes,
        extra_time_percent=extra_time_percent,
        video_bps=int(snapshot["video_bps"]),
        audio_bps=int(snapshot["audio_bps"]),
        chunk_seconds=int(snapshot["chunk_seconds"]),
    )
    quota["max_chunk_bytes"] = int(snapshot["max_chunk_bytes"])
    return quota


def _public_policy_view(snapshot: dict) -> Dict[str, object]:
    requires_gps = snapshot["location_mode"] == LocationMode.REQUIRED_GPS.value and not snapshot["location_waived"]
    return {
        "policy_version": snapshot["policy_version"],
        "location_mode": snapshot["location_mode"],
        "require_camera": bool(snapshot["require_camera"]),
        "require_microphone": bool(snapshot["require_microphone"]),
        "requires_location_gps": requires_gps,
        "location_waived": bool(snapshot["location_waived"]),
        "retention_days": int(snapshot["retention_days"]),
        "chunk_seconds": int(snapshot["chunk_seconds"]),
        "gps_sampling_interval_seconds": int(snapshot["gps_sampling_interval_seconds"]),
        "max_chunk_bytes": int(snapshot["max_chunk_bytes"]),
        "video_bps": int(snapshot["video_bps"]),
        "audio_bps": int(snapshot["audio_bps"]),
    }


def _record_event_with_replay(
    attempt,
    recording,
    event_type: str,
    severity: str = "info",
    occurred_at=None,
    duration_ms=None,
    details=None,
    idempotency_key: Optional[str] = None,
) -> Tuple[ProctoringEvent, bool]:
    clean_type = str(event_type or "").strip().lower()
    if clean_type not in ALLOWED_EVENT_TYPES:
        raise ProctoringServiceError("Unsupported proctoring event type.", 400, "invalid_event_type")

    # Derive severity strictly from the server-authoritative map; ignore untrusted client severity.
    clean_severity = SERVER_EVENT_SEVERITY_MAP.get(clean_type, "info")

    clean_idem_key = _normalize_idempotency_key(idempotency_key)
    if clean_idem_key:
        existing = ProctoringEvent.objects.filter(idempotency_key=clean_idem_key).first()
        if existing is not None:
            if existing.attempt_id != attempt.id:
                raise ProctoringServiceError(
                    "Idempotency key belongs to another attempt.", 409, "idempotency_conflict"
                )
            return existing, True

    now = timezone.now()
    if occurred_at is None:
        clean_occurred_at = now
    elif hasattr(occurred_at, "tzinfo"):
        clean_occurred_at = occurred_at if occurred_at.tzinfo is not None else timezone.make_aware(occurred_at)
    else:
        parsed = parse_capture_timestamp(occurred_at)
        if parsed is None:
            raise ProctoringServiceError("Invalid event timestamp.", 400, "invalid_timestamp")
        clean_occurred_at = parsed
    # Clamp excessive past/future skew without rejecting valid clock jitter.
    attempt_started_at = getattr(attempt, "started_at", None)
    if attempt_started_at is not None:
        if attempt_started_at.tzinfo is None:
            attempt_started_at = timezone.make_aware(attempt_started_at)
        lower_bound = attempt_started_at - timedelta(seconds=60)
        if clean_occurred_at < lower_bound:
            clean_occurred_at = lower_bound
    upper_bound = now + timedelta(seconds=60)
    if clean_occurred_at > upper_bound:
        clean_occurred_at = upper_bound

    clean_duration_ms = None
    if duration_ms is not None and duration_ms != "":
        clean_duration_ms = _parse_bounded_int(duration_ms, "duration_ms", 0, MAX_EVENT_DURATION_MS)

    safe_details = sanitize_event_details(details)

    try:
        event = ProctoringEvent.objects.create(
            attempt=attempt,
            recording=recording,
            event_type=clean_type,
            severity=clean_severity,
            occurred_at=clean_occurred_at,
            duration_ms=clean_duration_ms,
            details=safe_details,
            idempotency_key=clean_idem_key,
        )
    except IntegrityError:
        if clean_idem_key:
            existing = ProctoringEvent.objects.filter(idempotency_key=clean_idem_key).first()
            if existing is not None:
                if existing.attempt_id != attempt.id:
                    raise ProctoringServiceError(
                        "Idempotency key belongs to another attempt.", 409, "idempotency_conflict"
                    )
                return existing, True
        raise

    return event, False


def record_event(
    attempt,
    recording,
    event_type: str,
    severity: str = "info",
    occurred_at=None,
    duration_ms=None,
    details=None,
    idempotency_key: Optional[str] = None,
) -> ProctoringEvent:
    """Create a sanitized, allowlisted, idempotent ProctoringEvent."""
    event, _ = _record_event_with_replay(
        attempt=attempt,
        recording=recording,
        event_type=event_type,
        severity=severity,
        occurred_at=occurred_at,
        duration_ms=duration_ms,
        details=details,
        idempotency_key=idempotency_key,
    )
    return event


def compute_location_gaps(samples, interval_seconds: int = 60) -> List[Dict[str, object]]:
    """
    Detect missing intervals between consecutive location samples without inventing coordinates.
    Flags a gap whenever consecutive samples exceed max(interval * 2, interval + 30) seconds.
    """
    interval = max(1, int(interval_seconds or 60))
    threshold_seconds = max(interval * 2, interval + 30)
    timestamps = []
    for sample in samples or ():
        raw_ts = sample.get("captured_at") if isinstance(sample, dict) else getattr(sample, "captured_at", None)
        if raw_ts is None:
            continue
        if hasattr(raw_ts, "tzinfo"):
            dt = raw_ts if raw_ts.tzinfo is not None else timezone.make_aware(raw_ts)
        else:
            dt = parse_capture_timestamp(raw_ts)
            if dt is None:
                continue
        timestamps.append(dt)

    if len(timestamps) < 2:
        return []

    timestamps.sort()
    gaps: List[Dict[str, object]] = []
    for prev_dt, curr_dt in zip(timestamps, timestamps[1:]):
        gap_seconds = (curr_dt - prev_dt).total_seconds()
        if gap_seconds > threshold_seconds:
            expected_missed = max(1, int(gap_seconds // interval) - 1)
            gaps.append(
                {
                    "from_at": prev_dt.isoformat(),
                    "to_at": curr_dt.isoformat(),
                    "gap_seconds": round(gap_seconds, 1),
                    "expected_samples_missed": expected_missed,
                }
            )
    return gaps


def compute_track_gaps(recording: ProctoringRecording) -> Dict[str, object]:
    """Compute verified counts, failed counts, and missing chunk indices for video and audio."""
    rows = list(
        ProctoringRecordingChunk.objects.filter(recording=recording).values(
            "media_kind", "chunk_index", "upload_status"
        )
    )
    tracks: Dict[str, Dict[str, object]] = {}
    total_verified = 0
    total_failed = 0
    total_gaps = 0

    for kind in ("video", "audio"):
        kind_rows = [r for r in rows if r["media_kind"] == kind]
        verified_indices = sorted({r["chunk_index"] for r in kind_rows if r["upload_status"] == "verified"})
        failed_indices = sorted({r["chunk_index"] for r in kind_rows if r["upload_status"] == "failed"})
        if kind_rows:
            max_idx = max(r["chunk_index"] for r in kind_rows)
            verified_set = set(verified_indices)
            missing_indices = [idx for idx in range(0, max_idx + 1) if idx not in verified_set]
        else:
            max_idx = None
            missing_indices = []
        tracks[kind] = {
            "verified_count": len(verified_indices),
            "failed_count": len(failed_indices),
            "max_chunk_index": max_idx,
            "missing_indices": missing_indices[:200],
            "gap_count": len(missing_indices),
        }
        total_verified += len(verified_indices)
        total_failed += len(failed_indices)
        total_gaps += len(missing_indices)

    return {
        "video": tracks["video"],
        "audio": tracks["audio"],
        "total_verified": total_verified,
        "total_failed": total_failed,
        "total_gaps": total_gaps,
    }


def _recompute_recording_counters(recording: ProctoringRecording) -> Dict[str, object]:
    gaps = compute_track_gaps(recording)
    verified_qs = ProctoringRecordingChunk.objects.filter(
        recording=recording, upload_status="verified"
    )
    total_size = verified_qs.aggregate(total=models.Sum("size_bytes"))["total"] or 0
    video_dur_ms = (
        verified_qs.filter(media_kind="video").aggregate(total=models.Sum("duration_ms"))["total"] or 0
    )
    audio_dur_ms = (
        verified_qs.filter(media_kind="audio").aggregate(total=models.Sum("duration_ms"))["total"] or 0
    )

    recording.video_chunks_uploaded = int(gaps["video"]["verified_count"])
    recording.audio_chunks_uploaded = int(gaps["audio"]["verified_count"])
    recording.uploaded_chunks = int(gaps["total_verified"])
    recording.failed_chunks_count = int(gaps["total_failed"])
    recording.gap_count = int(gaps["total_gaps"])
    recording.total_size_bytes = int(total_size)
    recording.duration_seconds = int(round(max(video_dur_ms, audio_dur_ms) / 1000.0))
    return gaps


def init_session(attempt, candidate, browser_info=None) -> Dict[str, object]:
    """Initialize or refresh a proctoring recording session (never fails if R2 is unconfigured)."""
    _assert_attempt_ownership(attempt, candidate)
    now = timezone.now()
    if _is_attempt_locked(attempt):
        raise ProctoringServiceError(
            "This attempt has already been submitted and is locked.", 409, "attempt_locked"
        )
    if _is_attempt_expired(attempt, now):
        raise ProctoringServiceError("This attempt has expired.", 409, "attempt_expired")

    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    _require_consent_for_policy(attempt, snapshot)
    quota = _compute_quota_for_attempt(attempt, candidate, snapshot)
    storage = get_proctoring_storage()
    storage_backend = _safe_persisted_storage_backend(storage.backend_name)
    retention_expires_at = now + timedelta(days=int(snapshot["retention_days"]))
    clean_browser = sanitize_browser_info(browser_info)

    with transaction.atomic():
        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is None:
            try:
                recording = ProctoringRecording.objects.create(
                    attempt=attempt,
                    storage_backend=storage_backend,
                    location_mode=snapshot["location_mode"],
                    configured_video_bps=int(snapshot["video_bps"]),
                    configured_audio_bps=int(snapshot["audio_bps"]),
                    gps_sampling_interval_seconds=int(snapshot["gps_sampling_interval_seconds"]),
                    quota_max_bytes=int(quota["max_attempt_bytes"]),
                    expected_chunks=int(quota["expected_chunks"]),
                    retention_expires_at=retention_expires_at,
                    browser_info=clean_browser,
                    last_heartbeat_at=now,
                )
            except IntegrityError:
                recording = ProctoringRecording.objects.select_for_update().get(attempt=attempt)

        if recording.deleted_at is not None:
            raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")
        if recording.retention_expires_at is not None and now >= recording.retention_expires_at:
            raise ProctoringServiceError(
                "The retention window for this recording session has expired.",
                410,
                "retention_expired",
            )
        if recording.session_state == "withdrawn":
            raise ProctoringServiceError(
                "Proctoring consent has been withdrawn for this attempt.", 403, "consent_withdrawn"
            )
        if recording.session_state in TERMINAL_SESSION_STATES:
            raise ProctoringServiceError(
                "This proctoring session has already been finalized.", 409, "session_already_finalized"
            )

        if not recording.object_prefix:
            recording.object_prefix = f"proctoring/{candidate.id}/{attempt.id}/{recording.id}/"
        recording.storage_backend = storage_backend
        recording.location_mode = snapshot["location_mode"]
        recording.configured_video_bps = int(snapshot["video_bps"])
        recording.configured_audio_bps = int(snapshot["audio_bps"])
        recording.gps_sampling_interval_seconds = int(snapshot["gps_sampling_interval_seconds"])
        recording.quota_max_bytes = int(quota["max_attempt_bytes"])
        recording.expected_chunks = int(quota["expected_chunks"])
        recording.retention_expires_at = recording.retention_expires_at or retention_expires_at
        if clean_browser:
            recording.browser_info = clean_browser
        recording.last_heartbeat_at = now
        recording.save(
            update_fields=[
                "object_prefix",
                "storage_backend",
                "location_mode",
                "configured_video_bps",
                "configured_audio_bps",
                "gps_sampling_interval_seconds",
                "quota_max_bytes",
                "expected_chunks",
                "retention_expires_at",
                "browser_info",
                "last_heartbeat_at",
                "updated_at",
            ]
        )

        record_event(
            attempt=attempt,
            recording=recording,
            event_type="session_initialized",
            severity="info",
            occurred_at=now,
            details={
                "storage_backend": storage.backend_name,
                "storage_configured": bool(storage.is_configured()),
                "chunk_seconds": int(snapshot["chunk_seconds"]),
                "gps_sampling_interval_seconds": int(snapshot["gps_sampling_interval_seconds"]),
            },
            idempotency_key=f"session_init:{recording.id}",
        )

        gaps = compute_track_gaps(recording)

    max_video_idx = gaps["video"]["max_chunk_index"]
    max_audio_idx = gaps["audio"]["max_chunk_index"]
    next_video_idx = 0 if max_video_idx is None else int(max_video_idx) + 1
    next_audio_idx = 0 if max_audio_idx is None else int(max_audio_idx) + 1

    return {
        "is_mock_test": False,
        "session_id": str(recording.id),
        "session_state": recording.session_state,
        "recording_status": recording.recording_status,
        "policy": _public_policy_view(snapshot),
        "quota": {
            "max_attempt_bytes": int(recording.quota_max_bytes),
            "max_chunk_bytes": int(snapshot["max_chunk_bytes"]),
            "expected_chunks": int(recording.expected_chunks),
        },
        "storage": storage.status_dict(),
        "resume": {
            "uploaded_chunks": recording.uploaded_chunks,
            "video_chunks_uploaded": recording.video_chunks_uploaded,
            "audio_chunks_uploaded": recording.audio_chunks_uploaded,
            "failed_chunks_count": recording.failed_chunks_count,
            "gap_count": recording.gap_count,
            "max_video_chunk_index": max_video_idx,
            "max_audio_chunk_index": max_audio_idx,
            "next_video_chunk_index": next_video_idx,
            "next_audio_chunk_index": next_audio_idx,
        },
    }


def start_session(
    attempt,
    candidate,
    video_active: Optional[bool] = None,
    audio_active: Optional[bool] = None,
) -> Dict[str, object]:
    """Transition an initialized proctoring session into active recording."""
    _assert_attempt_ownership(attempt, candidate)
    now = timezone.now()
    if _is_attempt_locked(attempt):
        raise ProctoringServiceError(
            "This attempt has already been submitted and is locked.", 409, "attempt_locked"
        )
    if _is_attempt_expired(attempt, now):
        raise ProctoringServiceError("This attempt has expired.", 409, "attempt_expired")

    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    active_consent = _require_consent_for_policy(attempt, snapshot)

    with transaction.atomic():
        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is None:
            raise ProctoringServiceError(
                "Proctoring session must be initialized before starting.",
                409,
                "session_not_initialized",
            )
        if recording.deleted_at is not None:
            raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")
        if recording.retention_expires_at is not None and now >= recording.retention_expires_at:
            raise ProctoringServiceError(
                "The retention window for this recording session has expired.",
                410,
                "retention_expired",
            )
        if recording.session_state == "withdrawn":
            raise ProctoringServiceError(
                "Proctoring consent has been withdrawn for this attempt.", 403, "consent_withdrawn"
            )
        if recording.session_state in TERMINAL_SESSION_STATES:
            raise ProctoringServiceError(
                "This proctoring session has already been finalized.", 409, "session_already_finalized"
            )

        previous_state = recording.session_state
        first_start = recording.recording_started_at is None
        recording.session_state = "active"
        recording.recording_status = "recording"
        if first_start:
            recording.recording_started_at = now
        recording.last_heartbeat_at = now
        recording.save(
            update_fields=[
                "session_state",
                "recording_status",
                "recording_started_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )

        if previous_state == "interrupted":
            record_event(
                attempt=attempt,
                recording=recording,
                event_type="recording_resumed",
                severity="info",
                occurred_at=now,
                details={"previous_state": previous_state},
            )
        else:
            record_event(
                attempt=attempt,
                recording=recording,
                event_type="session_started",
                severity="info",
                occurred_at=now,
                details={"previous_state": previous_state},
                idempotency_key=f"session_start:{recording.id}",
            )

        if first_start:
            if active_consent.consent_camera and video_active is True:
                record_event(
                    attempt=attempt,
                    recording=recording,
                    event_type="camera_recording_started",
                    severity="info",
                    occurred_at=now,
                    idempotency_key=f"cam_start:{recording.id}",
                )
            if active_consent.consent_microphone and audio_active is True:
                record_event(
                    attempt=attempt,
                    recording=recording,
                    event_type="mic_recording_started",
                    severity="info",
                    occurred_at=now,
                    idempotency_key=f"mic_start:{recording.id}",
                )

    return get_candidate_session_status(attempt, candidate)


def _chunk_response_payload(recording: ProctoringRecording, chunk: ProctoringRecordingChunk, replayed: bool) -> Dict[str, object]:
    return {
        "replayed": replayed,
        "chunk_id": str(chunk.id),
        "media_kind": chunk.media_kind,
        "chunk_index": chunk.chunk_index,
        "mime_type": chunk.mime_type,
        "size_bytes": chunk.size_bytes,
        "duration_ms": chunk.duration_ms,
        "sha256_checksum": chunk.sha256_checksum,
        "upload_status": chunk.upload_status,
        "verified_at": chunk.verified_at.isoformat() if chunk.verified_at else None,
        "uploaded_chunks": recording.uploaded_chunks,
        "video_chunks_uploaded": recording.video_chunks_uploaded,
        "audio_chunks_uploaded": recording.audio_chunks_uploaded,
        "failed_chunks_count": recording.failed_chunks_count,
        "gap_count": recording.gap_count,
        "total_size_bytes": recording.total_size_bytes,
    }


def _best_effort_delete_uploaded_object(storage_backend, object_key: str) -> None:
    try:
        storage_backend.delete_object(object_key)
    except Exception as del_exc:
        logger.warning(
            "Failed to clean up orphaned proctoring chunk object (err=%s)",
            type(del_exc).__name__,
        )


def _assert_chunk_upload_allowed(attempt, recording, now) -> None:
    if recording is None:
        raise ProctoringServiceError(
            "Proctoring session must be initialized before uploading chunks.",
            409,
            "session_not_initialized",
        )
    if recording.deleted_at is not None:
        raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")
    if recording.session_state == "withdrawn":
        raise ProctoringServiceError(
            "Proctoring consent has been withdrawn for this attempt.", 403, "consent_withdrawn"
        )
    if recording.session_state in TERMINAL_SESSION_STATES:
        raise ProctoringServiceError(
            "This proctoring session has already been finalized.", 409, "session_already_finalized"
        )
    if _is_attempt_locked(attempt):
        lock_ref = attempt.submitted_at or attempt.locked_at
        within_flush_grace = (
            recording.session_state == "finalizing"
            and lock_ref is not None
            and now <= lock_ref + timedelta(seconds=FLUSH_GRACE_SECONDS)
        )
        if not within_flush_grace:
            raise ProctoringServiceError(
                "This attempt has already been submitted and is locked.", 409, "attempt_locked"
            )
    if _is_attempt_expired(attempt, now, grace_seconds=DEADLINE_GRACE_SECONDS):
        raise ProctoringServiceError("This attempt has expired.", 409, "attempt_expired")


def upload_chunk(
    attempt,
    candidate,
    media_kind: str,
    chunk_index,
    raw_bytes: bytes,
    declared_mime: str = "",
    idempotency_key: Optional[str] = None,
    sha256_claimed: Optional[str] = None,
    started_at=None,
    ended_at=None,
    duration_ms=0,
) -> Dict[str, object]:
    """Validate, verify, persist to external storage, and record a single video/audio chunk."""
    _assert_attempt_ownership(attempt, candidate)
    now = timezone.now()

    clean_kind = str(media_kind or "").strip().lower()
    if clean_kind not in ALLOWED_MEDIA_KINDS:
        raise ProctoringServiceError("media_kind must be 'video' or 'audio'.", 400, "invalid_media_kind")

    clean_index = _parse_bounded_int(chunk_index, "chunk_index", 0, MAX_CHUNK_INDEX)
    clean_idem_key = _normalize_idempotency_key(idempotency_key)
    clean_duration_ms = _parse_bounded_int(duration_ms if duration_ms is not None else 0, "duration_ms", 0, MAX_CHUNK_DURATION_MS)

    parsed_started_at = None
    if started_at is not None and started_at != "":
        parsed_started_at = parse_capture_timestamp(started_at)
        if parsed_started_at is None:
            raise ProctoringServiceError("Invalid chunk started_at timestamp.", 400, "invalid_timestamp")

    parsed_ended_at = None
    if ended_at is not None and ended_at != "":
        parsed_ended_at = parse_capture_timestamp(ended_at)
        if parsed_ended_at is None:
            raise ProctoringServiceError("Invalid chunk ended_at timestamp.", 400, "invalid_timestamp")

    max_future_skew = timedelta(minutes=5)
    if parsed_started_at is not None and parsed_started_at > now + max_future_skew:
        raise ProctoringServiceError(
            "Chunk started_at timestamp is too far in the future.", 400, "invalid_timestamp"
        )
    if parsed_ended_at is not None and parsed_ended_at > now + max_future_skew:
        raise ProctoringServiceError(
            "Chunk ended_at timestamp is too far in the future.", 400, "invalid_timestamp"
        )
    if (
        parsed_started_at is not None
        and parsed_ended_at is not None
        and parsed_ended_at < parsed_started_at
    ):
        raise ProctoringServiceError(
            "Chunk ended_at must be greater than or equal to started_at.",
            400,
            "invalid_timestamp",
        )

    if isinstance(raw_bytes, (bytearray, memoryview)):
        raw_bytes = bytes(raw_bytes)
    if not isinstance(raw_bytes, bytes) or len(raw_bytes) == 0:
        raise ProctoringServiceError("Chunk payload is empty.", 400, "empty_chunk")

    # Per-media consent enforcement (video requires camera consent, audio requires mic consent).
    active_consent = _require_active_consent(attempt)
    if clean_kind == "video" and not active_consent.consent_camera:
        raise ProctoringServiceError(
            "Camera consent is required before uploading video chunks.",
            403,
            "camera_consent_required",
        )
    if clean_kind == "audio" and not active_consent.consent_microphone:
        raise ProctoringServiceError(
            "Microphone consent is required before uploading audio chunks.",
            403,
            "microphone_consent_required",
        )

    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    max_chunk_bytes = int(snapshot["max_chunk_bytes"])
    if len(raw_bytes) > max_chunk_bytes:
        raise ProctoringServiceError(
            "Uploaded chunk exceeds the maximum allowed size.",
            413,
            "chunk_too_large",
            data={"max_chunk_bytes": max_chunk_bytes},
        )

    try:
        ok, normalized_mime, ext, validation_error = validate_media_chunk(
            raw_bytes,
            clean_kind,
            str(declared_mime or "").strip(),
            max_bytes=max_chunk_bytes,
        )
    except StorageValidationError:
        raise ProctoringServiceError("Media chunk validation failed.", 400, "invalid_media_chunk")

    if not ok or not normalized_mime or not ext:
        raise ProctoringServiceError(
            validation_error or "Invalid media chunk format.",
            400,
            "invalid_media_chunk",
        )

    actual_sha256 = compute_sha256(raw_bytes)
    if sha256_claimed is not None and str(sha256_claimed).strip() != "":
        if not verify_chunk_sha256(raw_bytes, str(sha256_claimed)):
            raise ProctoringServiceError("Chunk SHA-256 checksum mismatch.", 400, "checksum_mismatch")

    # Phase 1: Preflight checks without holding any DB row lock during external storage I/O.
    preflight_rec = ProctoringRecording.objects.filter(attempt=attempt).first()
    if preflight_rec is None:
        raise ProctoringServiceError(
            "Proctoring session must be initialized before uploading chunks.",
            409,
            "session_not_initialized",
        )
    if preflight_rec.deleted_at is not None:
        raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")

    if clean_idem_key:
        existing_by_key = ProctoringRecordingChunk.objects.filter(
            idempotency_key=clean_idem_key
        ).first()
        if existing_by_key is not None:
            if existing_by_key.recording_id != preflight_rec.id:
                raise ProctoringServiceError(
                    "Idempotency key belongs to another recording session.",
                    409,
                    "idempotency_conflict",
                )
            if (
                existing_by_key.media_kind != clean_kind
                or existing_by_key.chunk_index != clean_index
            ):
                raise ProctoringServiceError(
                    "Idempotency key is already bound to a different chunk slot.",
                    409,
                    "idempotency_conflict",
                )
            if existing_by_key.upload_status == "verified":
                if not verify_chunk_sha256(raw_bytes, existing_by_key.sha256_checksum):
                    raise ProctoringServiceError(
                        "Idempotent replay checksum mismatch for existing chunk.",
                        409,
                        "checksum_mismatch",
                    )
                return _chunk_response_payload(preflight_rec, existing_by_key, replayed=True)

    _assert_chunk_upload_allowed(attempt, preflight_rec, now)

    existing_slot_pre = ProctoringRecordingChunk.objects.filter(
        recording=preflight_rec, media_kind=clean_kind, chunk_index=clean_index
    ).first()
    if existing_slot_pre is not None and existing_slot_pre.upload_status == "verified":
        if not verify_chunk_sha256(raw_bytes, existing_slot_pre.sha256_checksum):
            raise ProctoringServiceError(
                "Chunk slot already holds verified evidence with a different checksum.",
                409,
                "checksum_mismatch",
            )
        return _chunk_response_payload(preflight_rec, existing_slot_pre, replayed=True)

    quota_max_bytes = int(preflight_rec.quota_max_bytes or 0)
    if quota_max_bytes > 0 and (int(preflight_rec.total_size_bytes or 0) + len(raw_bytes)) > quota_max_bytes:
        raise ProctoringServiceError(
            "Recording quota exceeded for this attempt.",
            413,
            "quota_exceeded",
            data={"quota_max_bytes": quota_max_bytes},
        )

    object_key = build_chunk_object_key(
        str(preflight_rec.id),
        str(candidate.id),
        str(attempt.id),
        clean_kind,
        clean_index,
        ext,
    )

    # Phase 2: Perform external storage write OUTSIDE transaction.atomic() / select_for_update().
    storage = get_proctoring_storage()
    storage_backend = _safe_persisted_storage_backend(storage.backend_name)
    failure_code = None
    failure_reason = None
    uploaded_to_storage = False

    try:
        storage.put_chunk(object_key, raw_bytes, normalized_mime)
        uploaded_to_storage = True
    except StorageNotConfiguredError:
        failure_code = "storage_not_configured"
        failure_reason = "storage_not_configured"
    except StorageValidationError:
        raise ProctoringServiceError("Media chunk rejected by storage backend.", 400, "invalid_media_chunk")
    except Exception as exc:
        logger.error(
            "Proctoring chunk write failed (recording=%s, kind=%s, idx=%d, err=%s)",
            preflight_rec.id,
            clean_kind,
            clean_index,
            type(exc).__name__,
        )
        failure_code = "storage_write_failed"
        failure_reason = "storage_write_failed"

    # Phase 3: Commit metadata row under lock; delete uploaded object best-effort on conflict/error.
    deferred_error: Optional[ProctoringServiceError] = None
    result_payload: Optional[Dict[str, object]] = None
    cleanup_orphan_object = False

    try:
        with transaction.atomic():
            recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
            if recording is None:
                cleanup_orphan_object = uploaded_to_storage
                raise ProctoringServiceError(
                    "Proctoring session must be initialized before uploading chunks.",
                    409,
                    "session_not_initialized",
                )
            if recording.deleted_at is not None:
                cleanup_orphan_object = uploaded_to_storage
                raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")

            if clean_idem_key:
                existing_by_key = ProctoringRecordingChunk.objects.filter(
                    idempotency_key=clean_idem_key
                ).first()
                if existing_by_key is not None:
                    if existing_by_key.recording_id != recording.id:
                        cleanup_orphan_object = uploaded_to_storage
                        raise ProctoringServiceError(
                            "Idempotency key belongs to another recording session.",
                            409,
                            "idempotency_conflict",
                        )
                    if (
                        existing_by_key.media_kind != clean_kind
                        or existing_by_key.chunk_index != clean_index
                    ):
                        cleanup_orphan_object = uploaded_to_storage
                        raise ProctoringServiceError(
                            "Idempotency key is already bound to a different chunk slot.",
                            409,
                            "idempotency_conflict",
                        )
                    if existing_by_key.upload_status == "verified":
                        cleanup_orphan_object = uploaded_to_storage
                        if not verify_chunk_sha256(raw_bytes, existing_by_key.sha256_checksum):
                            raise ProctoringServiceError(
                                "Idempotent replay checksum mismatch for existing chunk.",
                                409,
                                "checksum_mismatch",
                            )
                        result_payload = _chunk_response_payload(recording, existing_by_key, replayed=True)

            if result_payload is None:
                try:
                    _assert_chunk_upload_allowed(attempt, recording, now)
                except ProctoringServiceError:
                    cleanup_orphan_object = uploaded_to_storage
                    raise

                existing_slot = ProctoringRecordingChunk.objects.filter(
                    recording=recording, media_kind=clean_kind, chunk_index=clean_index
                ).first()
                if existing_slot is not None and existing_slot.upload_status == "verified":
                    cleanup_orphan_object = uploaded_to_storage
                    if not verify_chunk_sha256(raw_bytes, existing_slot.sha256_checksum):
                        raise ProctoringServiceError(
                            "Chunk slot already holds verified evidence with a different checksum.",
                            409,
                            "checksum_mismatch",
                        )
                    result_payload = _chunk_response_payload(recording, existing_slot, replayed=True)
                else:
                    locked_quota = int(recording.quota_max_bytes or 0)
                    if (
                        failure_code is None
                        and locked_quota > 0
                        and (int(recording.total_size_bytes or 0) + len(raw_bytes)) > locked_quota
                    ):
                        cleanup_orphan_object = uploaded_to_storage
                        raise ProctoringServiceError(
                            "Recording quota exceeded for this attempt.",
                            413,
                            "quota_exceeded",
                            data={"quota_max_bytes": locked_quota},
                        )

                    if failure_code is not None:
                        if existing_slot is not None:
                            existing_slot.mime_type = normalized_mime
                            existing_slot.size_bytes = len(raw_bytes)
                            existing_slot.duration_ms = clean_duration_ms
                            existing_slot.started_at = parsed_started_at
                            existing_slot.ended_at = parsed_ended_at
                            existing_slot.sha256_checksum = actual_sha256
                            existing_slot.upload_status = "failed"
                            existing_slot.error_message = failure_reason[:255]
                            existing_slot.retry_count = int(existing_slot.retry_count or 0) + 1
                            if clean_idem_key and existing_slot.idempotency_key is None:
                                existing_slot.idempotency_key = clean_idem_key
                            try:
                                existing_slot.save()
                            except IntegrityError:
                                raise ProctoringServiceError(
                                    "Chunk upload conflicted with an existing record.",
                                    409,
                                    "chunk_conflict",
                                )
                        else:
                            try:
                                ProctoringRecordingChunk.objects.create(
                                    recording=recording,
                                    media_kind=clean_kind,
                                    chunk_index=clean_index,
                                    idempotency_key=clean_idem_key,
                                    object_key="",
                                    mime_type=normalized_mime,
                                    size_bytes=len(raw_bytes),
                                    duration_ms=clean_duration_ms,
                                    started_at=parsed_started_at,
                                    ended_at=parsed_ended_at,
                                    sha256_checksum=actual_sha256,
                                    upload_status="failed",
                                    error_message=failure_reason[:255],
                                    retry_count=0,
                                )
                            except IntegrityError:
                                raise ProctoringServiceError(
                                    "Chunk upload conflicted with an existing record.",
                                    409,
                                    "chunk_conflict",
                                )

                        recording.storage_backend = storage_backend
                        recording.last_heartbeat_at = now
                        _recompute_recording_counters(recording)
                        recording.save(
                            update_fields=[
                                "storage_backend",
                                "uploaded_chunks",
                                "video_chunks_uploaded",
                                "audio_chunks_uploaded",
                                "failed_chunks_count",
                                "gap_count",
                                "total_size_bytes",
                                "duration_seconds",
                                "last_heartbeat_at",
                                "updated_at",
                            ]
                        )
                        record_event(
                            attempt=attempt,
                            recording=recording,
                            event_type="chunk_upload_failed",
                            severity="medium",
                            occurred_at=now,
                            details={
                                "media_kind": clean_kind,
                                "chunk_index": clean_index,
                                "reason": failure_reason,
                            },
                        )
                        status_code = 503 if failure_code == "storage_not_configured" else 502
                        message = (
                            "Proctoring recording storage is not configured."
                            if failure_code == "storage_not_configured"
                            else "Unable to persist media chunk to recording storage."
                        )
                        deferred_error = ProctoringServiceError(
                            message,
                            status_code=status_code,
                            code=failure_code,
                            data={
                                "media_kind": clean_kind,
                                "chunk_index": clean_index,
                                "storage": storage.status_dict(),
                            },
                        )
                    else:
                        was_retry = existing_slot is not None
                        if existing_slot is not None:
                            existing_slot.object_key = object_key
                            existing_slot.mime_type = normalized_mime
                            existing_slot.size_bytes = len(raw_bytes)
                            existing_slot.duration_ms = clean_duration_ms
                            existing_slot.started_at = parsed_started_at
                            existing_slot.ended_at = parsed_ended_at
                            existing_slot.sha256_checksum = actual_sha256
                            existing_slot.upload_status = "verified"
                            existing_slot.error_message = ""
                            existing_slot.retry_count = int(existing_slot.retry_count or 0) + 1
                            existing_slot.verified_at = now
                            if clean_idem_key and existing_slot.idempotency_key is None:
                                existing_slot.idempotency_key = clean_idem_key
                            try:
                                existing_slot.save()
                            except IntegrityError:
                                cleanup_orphan_object = True
                                raise ProctoringServiceError(
                                    "Chunk upload conflicted with an existing record.",
                                    409,
                                    "chunk_conflict",
                                )
                            chunk_row = existing_slot
                        else:
                            try:
                                chunk_row = ProctoringRecordingChunk.objects.create(
                                    recording=recording,
                                    media_kind=clean_kind,
                                    chunk_index=clean_index,
                                    idempotency_key=clean_idem_key,
                                    object_key=object_key,
                                    mime_type=normalized_mime,
                                    size_bytes=len(raw_bytes),
                                    duration_ms=clean_duration_ms,
                                    started_at=parsed_started_at,
                                    ended_at=parsed_ended_at,
                                    sha256_checksum=actual_sha256,
                                    upload_status="verified",
                                    error_message="",
                                    retry_count=0,
                                    verified_at=now,
                                )
                            except IntegrityError:
                                cleanup_orphan_object = True
                                raise ProctoringServiceError(
                                    "Chunk upload conflicted with an existing record.",
                                    409,
                                    "chunk_conflict",
                                )

                        recording.storage_backend = storage_backend
                        recording.last_heartbeat_at = now
                        if recording.recording_status == "pending":
                            recording.recording_status = "recording"
                        if recording.session_state == "interrupted":
                            recording.session_state = "active"
                            record_event(
                                attempt=attempt,
                                recording=recording,
                                event_type="recording_resumed",
                                severity="info",
                                occurred_at=now,
                                details={"media_kind": clean_kind, "chunk_index": clean_index},
                            )
                        if was_retry:
                            record_event(
                                attempt=attempt,
                                recording=recording,
                                event_type="chunk_upload_retried",
                                severity="info",
                                occurred_at=now,
                                details={
                                    "media_kind": clean_kind,
                                    "chunk_index": clean_index,
                                    "retry_count": chunk_row.retry_count,
                                },
                            )

                        _recompute_recording_counters(recording)
                        recording.save(
                            update_fields=[
                                "storage_backend",
                                "session_state",
                                "recording_status",
                                "uploaded_chunks",
                                "video_chunks_uploaded",
                                "audio_chunks_uploaded",
                                "failed_chunks_count",
                                "gap_count",
                                "total_size_bytes",
                                "duration_seconds",
                                "last_heartbeat_at",
                                "updated_at",
                            ]
                        )
                        result_payload = _chunk_response_payload(recording, chunk_row, replayed=False)
    except ProctoringServiceError:
        if cleanup_orphan_object:
            _best_effort_delete_uploaded_object(storage, object_key)
        raise
    except Exception:
        if uploaded_to_storage and result_payload is None:
            _best_effort_delete_uploaded_object(storage, object_key)
        raise

    if cleanup_orphan_object:
        _best_effort_delete_uploaded_object(storage, object_key)

    if deferred_error is not None:
        raise deferred_error

    return result_payload


def record_location_sample(
    attempt,
    candidate,
    payload: dict,
    idempotency_key: Optional[str] = None,
) -> Dict[str, object]:
    """Persist a consent-based rounded periodic GPS sample without logging or echoing coordinates."""
    _assert_attempt_ownership(attempt, candidate)
    now = timezone.now()

    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    mode = snapshot["location_mode"]
    if mode not in (LocationMode.REQUIRED_GPS.value, LocationMode.OPTIONAL_GPS.value):
        raise ProctoringServiceError(
            "Browser location verification is not enabled for this round.",
            400,
            "location_not_enabled",
        )

    active_consent = _require_active_consent(attempt)
    if not active_consent.consent_location:
        raise ProctoringServiceError(
            "Location consent must be recorded before submitting location samples.",
            403,
            "location_consent_required",
        )

    if not isinstance(payload, dict):
        raise ProctoringServiceError("Invalid location payload.", 400, "invalid_location")

    raw_key = idempotency_key if idempotency_key is not None else payload.get("idempotency_key")
    clean_idem_key = _normalize_idempotency_key(raw_key)

    # Check idempotency key ownership first to block cross-candidate replay attacks.
    if clean_idem_key:
        existing = ProctoringLocationSample.objects.filter(idempotency_key=clean_idem_key).first()
        if existing is not None:
            if existing.attempt_id != attempt.id or existing.candidate_id != candidate.id:
                raise ProctoringServiceError(
                    "Idempotency key belongs to another attempt.", 409, "idempotency_conflict"
                )
            samples_count = ProctoringLocationSample.objects.filter(attempt=attempt).count()
            return {
                "is_mock_test": False,
                "replayed": True,
                "sample_id": str(existing.id),
                "accuracy_m": existing.accuracy_m,
                "captured_at": existing.captured_at.isoformat(),
                "location_samples_count": samples_count,
                "location_verified": True,
            }

    if _is_attempt_locked(attempt):
        raise ProctoringServiceError(
            "This attempt has already been submitted and is locked.", 409, "attempt_locked"
        )
    if _is_attempt_expired(attempt, now):
        raise ProctoringServiceError("This attempt has expired.", 409, "attempt_expired")

    cleaned, validation_error = validate_location_payload(payload)
    if validation_error or cleaned is None:
        raise ProctoringServiceError(
            validation_error or "Invalid location payload.", 400, "invalid_location"
        )

    raw_source = str(payload.get("source") or "browser_geolocation").strip().lower()
    clean_source = raw_source if raw_source in ALLOWED_LOCATION_SOURCES else "browser_geolocation"
    retention_expires_at = now + timedelta(days=int(snapshot["retention_days"]))

    with transaction.atomic():
        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is None:
            try:
                recording = ProctoringRecording.objects.create(
                    attempt=attempt,
                    storage_backend="none",
                    location_mode=mode,
                    retention_expires_at=retention_expires_at,
                )
            except IntegrityError:
                recording = ProctoringRecording.objects.select_for_update().get(attempt=attempt)

        if recording.deleted_at is not None:
            raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")
        if recording.retention_expires_at is not None and now >= recording.retention_expires_at:
            raise ProctoringServiceError(
                "The retention window for this recording session has expired.",
                410,
                "retention_expired",
            )
        if recording.session_state == "withdrawn":
            raise ProctoringServiceError(
                "Proctoring consent has been withdrawn for this attempt.", 403, "consent_withdrawn"
            )
        if recording.session_state in TERMINAL_SESSION_STATES:
            raise ProctoringServiceError(
                "This proctoring session has already been finalized.", 409, "session_already_finalized"
            )

        if clean_idem_key:
            existing = ProctoringLocationSample.objects.filter(idempotency_key=clean_idem_key).first()
            if existing is not None:
                if existing.attempt_id != attempt.id or existing.candidate_id != candidate.id:
                    raise ProctoringServiceError(
                        "Idempotency key belongs to another attempt.", 409, "idempotency_conflict"
                    )
                samples_count = ProctoringLocationSample.objects.filter(attempt=attempt).count()
                return {
                    "is_mock_test": False,
                    "replayed": True,
                    "sample_id": str(existing.id),
                    "accuracy_m": existing.accuracy_m,
                    "captured_at": existing.captured_at.isoformat(),
                    "location_samples_count": samples_count,
                    "location_verified": True,
                }

        sample = ProctoringLocationSample.objects.create(
            candidate=candidate,
            attempt=attempt,
            recording=recording,
            latitude=cleaned["latitude"],
            longitude=cleaned["longitude"],
            accuracy_m=cleaned["accuracy_m"],
            captured_at=cleaned["captured_at"],
            source=clean_source,
            idempotency_key=clean_idem_key,
        )

        recording.location_mode = mode
        if recording.initial_lat is None or recording.initial_lng is None:
            recording.initial_lat = cleaned["latitude"]
            recording.initial_lng = cleaned["longitude"]
            recording.initial_accuracy_m = cleaned["accuracy_m"]
        recording.latest_lat = cleaned["latitude"]
        recording.latest_lng = cleaned["longitude"]
        recording.latest_accuracy_m = cleaned["accuracy_m"]
        recording.location_drift_m = haversine_meters(
            recording.initial_lat,
            recording.initial_lng,
            cleaned["latitude"],
            cleaned["longitude"],
        )
        samples_count = ProctoringLocationSample.objects.filter(attempt=attempt).count()
        recording.location_samples_count = samples_count
        recording.last_heartbeat_at = now
        if recording.retention_expires_at is None:
            recording.retention_expires_at = retention_expires_at
        recording.save(
            update_fields=[
                "location_mode",
                "initial_lat",
                "initial_lng",
                "initial_accuracy_m",
                "latest_lat",
                "latest_lng",
                "latest_accuracy_m",
                "location_drift_m",
                "location_samples_count",
                "last_heartbeat_at",
                "retention_expires_at",
                "updated_at",
            ]
        )

    return {
        "is_mock_test": False,
        "replayed": False,
        "sample_id": str(sample.id),
        "accuracy_m": sample.accuracy_m,
        "captured_at": sample.captured_at.isoformat(),
        "location_samples_count": samples_count,
        "location_verified": True,
    }


def complete_session(
    attempt,
    candidate,
    reason: str = "submitted",
    expected_video_chunks=None,
    expected_audio_chunks=None,
    had_interruptions: bool = False,
    recorder_unavailable: bool = False,
    failed_chunks_count=None,
    pending_chunks_count=None,
) -> Dict[str, object]:
    """
    Finalize a proctoring session strictly from verified server-side chunk state.
    Never alters Candidate.pipeline_stage or ApplicantRoundAttempt status/scores.
    """
    _assert_attempt_ownership(attempt, candidate)
    now = timezone.now()

    exp_video = None
    if expected_video_chunks is not None:
        exp_video = _parse_bounded_int(
            expected_video_chunks, "expected_video_chunks", 0, MAX_CHUNK_INDEX + 1
        )
    exp_audio = None
    if expected_audio_chunks is not None:
        exp_audio = _parse_bounded_int(
            expected_audio_chunks, "expected_audio_chunks", 0, MAX_CHUNK_INDEX + 1
        )
    client_failed_chunks = 0
    if failed_chunks_count is not None:
        client_failed_chunks = _parse_bounded_int(
            failed_chunks_count, "failed_chunks_count", 0, MAX_CHUNK_INDEX + 1
        )
    client_pending_chunks = 0
    if pending_chunks_count is not None:
        client_pending_chunks = _parse_bounded_int(
            pending_chunks_count, "pending_chunks_count", 0, MAX_CHUNK_INDEX + 1
        )
    flag_had_interruptions = bool(had_interruptions)
    flag_recorder_unavailable = bool(recorder_unavailable)

    clean_reason = str(reason or "submitted").strip()[:64] or "submitted"

    with transaction.atomic():
        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is None:
            raise ProctoringServiceError(
                "Proctoring session has not been initialized.", 409, "session_not_initialized"
            )
        if recording.deleted_at is not None:
            raise ProctoringServiceError("This recording session is no longer available.", 409, "session_deleted")
        if recording.session_state in TERMINAL_SESSION_STATES:
            # Idempotent: never downgrade an already finalized session or append duplicate events.
            return get_candidate_session_status(attempt, candidate)

        gaps = _recompute_recording_counters(recording)
        active_consent = _get_active_consent(attempt)
        snapshot = get_round_policy_snapshot(attempt.round, candidate)
        consent_withdrawn = _has_withdrawn_consent_only(attempt) or recording.session_state == "withdrawn"

        video_required = bool(active_consent.consent_camera) if active_consent else bool(snapshot["require_camera"])
        audio_required = (
            bool(active_consent.consent_microphone) if active_consent else bool(snapshot["require_microphone"])
        )
        missing_consented_video = video_required and int(gaps["video"]["verified_count"]) == 0
        missing_consented_audio = audio_required and int(gaps["audio"]["verified_count"]) == 0
        has_missing_consented_track = missing_consented_video or missing_consented_audio

        has_client_reported_issues = (
            flag_had_interruptions
            or flag_recorder_unavailable
            or client_failed_chunks > 0
            or client_pending_chunks > 0
        )

        video_mismatch = exp_video is not None and gaps["video"]["verified_count"] != exp_video
        audio_mismatch = exp_audio is not None and gaps["audio"]["verified_count"] != exp_audio
        has_expected_mismatch = video_mismatch or audio_mismatch

        verified_manifest_rows = list(
            ProctoringRecordingChunk.objects.filter(
                recording=recording, upload_status="verified"
            )
            .order_by("media_kind", "chunk_index")
            .values_list("media_kind", "chunk_index", "sha256_checksum")
        )
        if verified_manifest_rows:
            manifest_bytes = json.dumps(
                [[kind, idx, checksum] for kind, idx, checksum in verified_manifest_rows],
                separators=(",", ":"),
            ).encode("utf-8")
            recording.sha256_manifest = compute_sha256(manifest_bytes)
        else:
            recording.sha256_manifest = ""

        if recording.session_state == "terminated":
            event_type = None
        elif consent_withdrawn:
            recording.session_state = "withdrawn"
            recording.recording_status = "incomplete"
            event_type = "session_incomplete"
        elif (
            gaps["total_verified"] > 0
            and gaps["total_failed"] == 0
            and gaps["total_gaps"] == 0
            and not has_expected_mismatch
            and not has_client_reported_issues
            and not has_missing_consented_track
        ):
            recording.session_state = "completed"
            recording.recording_status = "completed"
            event_type = "session_finalized"
        else:
            recording.session_state = "incomplete"
            recording.recording_status = "incomplete"
            event_type = "session_incomplete"

        if exp_video is not None or exp_audio is not None:
            recording.expected_chunks = (
                exp_video if exp_video is not None else int(gaps["video"]["verified_count"])
            ) + (
                exp_audio if exp_audio is not None else int(gaps["audio"]["verified_count"])
            )

        recording.recording_ended_at = recording.recording_ended_at or now
        recording.finalized_at = recording.finalized_at or now
        recording.last_heartbeat_at = now
        recording.save(
            update_fields=[
                "expected_chunks",
                "uploaded_chunks",
                "video_chunks_uploaded",
                "audio_chunks_uploaded",
                "failed_chunks_count",
                "gap_count",
                "total_size_bytes",
                "duration_seconds",
                "sha256_manifest",
                "session_state",
                "recording_status",
                "recording_ended_at",
                "finalized_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )

        if event_type is not None:
            record_event(
                attempt=attempt,
                recording=recording,
                event_type=event_type,
                severity="info" if event_type == "session_finalized" else "low",
                occurred_at=now,
                details={
                    "reason": clean_reason,
                    "session_state": recording.session_state,
                    "verified_chunks": int(gaps["total_verified"]),
                    "video_verified": int(gaps["video"]["verified_count"]),
                    "audio_verified": int(gaps["audio"]["verified_count"]),
                    "failed_chunks_count": int(gaps["total_failed"]),
                    "client_failed_chunks_count": client_failed_chunks,
                    "pending_chunks_count": client_pending_chunks,
                    "gap_count": int(gaps["total_gaps"]),
                    "expected_mismatch": has_expected_mismatch,
                    "had_interruptions": flag_had_interruptions,
                    "recorder_unavailable": flag_recorder_unavailable,
                    "missing_consented_video": missing_consented_video,
                    "missing_consented_audio": missing_consented_audio,
                },
            )

    return get_candidate_session_status(attempt, candidate)


def withdraw_consent(attempt, candidate, note: str = "") -> Dict[str, object]:
    """Mark active consents withdrawn without deleting existing evidence or altering scores."""
    _assert_attempt_ownership(attempt, candidate)
    if _is_attempt_locked(attempt):
        raise ProctoringServiceError(
            "Consent cannot be withdrawn after the attempt has already been submitted.",
            409,
            "attempt_already_submitted",
        )
    now = timezone.now()
    clean_note = str(note or "").strip()[:500]

    with transaction.atomic():
        active_qs = ProctoringConsent.objects.select_for_update().filter(
            attempt=attempt, withdrawn_at__isnull=True
        )
        withdrawn_count = active_qs.update(withdrawn_at=now)

        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is not None and recording.deleted_at is None:
            recording.session_state = "withdrawn"
            if recording.recording_status not in ("deleted", "corrupted"):
                recording.recording_status = "incomplete"
            recording.recording_ended_at = recording.recording_ended_at or now
            recording.finalized_at = recording.finalized_at or now
            recording.last_heartbeat_at = now
            recording.save(
                update_fields=[
                    "session_state",
                    "recording_status",
                    "recording_ended_at",
                    "finalized_at",
                    "last_heartbeat_at",
                    "updated_at",
                ]
            )

        record_event(
            attempt=attempt,
            recording=recording,
            event_type="consent_withdrawn",
            severity="medium",
            occurred_at=now,
            details={
                "withdrawn_records": int(withdrawn_count),
                "has_note": bool(clean_note),
            },
        )

    status = get_candidate_session_status(attempt, candidate)
    status["withdrawn"] = True
    status["withdrawn_records"] = int(withdrawn_count)
    return status


def get_candidate_session_status(attempt, candidate) -> Dict[str, object]:
    """
    Return strictly sanitized candidate-facing session status.
    Omits internal review notes, reviewer emails, review_status, raw GPS coordinates,
    object keys, storage credentials, and any other candidate's data.
    """
    _assert_attempt_ownership(attempt, candidate)
    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    prereqs = evaluate_proctoring_prerequisites(attempt)
    quota = _compute_quota_for_attempt(attempt, candidate, snapshot)
    storage = get_proctoring_storage()
    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    consent_withdrawn = _has_withdrawn_consent_only(attempt)

    if recording is not None:
        gaps = compute_track_gaps(recording)
        session_id = str(recording.id)
        session_state = recording.session_state
        recording_status = recording.recording_status
        recording_started_at = recording.recording_started_at.isoformat() if recording.recording_started_at else None
        recording_ended_at = recording.recording_ended_at.isoformat() if recording.recording_ended_at else None
        last_heartbeat_at = recording.last_heartbeat_at.isoformat() if recording.last_heartbeat_at else None
        finalized_at = recording.finalized_at.isoformat() if recording.finalized_at else None
        chunks_info = {
            "uploaded_chunks": int(recording.uploaded_chunks),
            "video_chunks_uploaded": int(recording.video_chunks_uploaded),
            "audio_chunks_uploaded": int(recording.audio_chunks_uploaded),
            "failed_chunks_count": int(recording.failed_chunks_count),
            "gap_count": int(recording.gap_count),
            "total_size_bytes": int(recording.total_size_bytes),
            "duration_seconds": int(recording.duration_seconds),
            "tracks": {
                "video": gaps["video"],
                "audio": gaps["audio"],
            },
        }
        samples_count = int(recording.location_samples_count or 0)
        max_attempt_bytes = int(recording.quota_max_bytes or quota["max_attempt_bytes"])
        expected_chunks = int(recording.expected_chunks or quota["expected_chunks"])
    else:
        empty_track = {
            "verified_count": 0,
            "failed_count": 0,
            "max_chunk_index": None,
            "missing_indices": [],
            "gap_count": 0,
        }
        session_id = None
        session_state = "withdrawn" if consent_withdrawn else "not_started"
        recording_status = "pending"
        recording_started_at = None
        recording_ended_at = None
        last_heartbeat_at = None
        finalized_at = None
        chunks_info = {
            "uploaded_chunks": 0,
            "video_chunks_uploaded": 0,
            "audio_chunks_uploaded": 0,
            "failed_chunks_count": 0,
            "gap_count": 0,
            "total_size_bytes": 0,
            "duration_seconds": 0,
            "tracks": {
                "video": empty_track,
                "audio": dict(empty_track),
            },
        }
        samples_count = 0
        max_attempt_bytes = int(quota["max_attempt_bytes"])
        expected_chunks = int(quota["expected_chunks"])

    return {
        "is_mock_test": False,
        "session_id": session_id,
        "session_state": session_state,
        "recording_status": recording_status,
        "recording_started_at": recording_started_at,
        "recording_ended_at": recording_ended_at,
        "last_heartbeat_at": last_heartbeat_at,
        "finalized_at": finalized_at,
        "consent_withdrawn": consent_withdrawn,
        "storage": storage.status_dict(),
        "policy": _public_policy_view(snapshot),
        "quota": {
            "max_attempt_bytes": max_attempt_bytes,
            "max_chunk_bytes": int(snapshot["max_chunk_bytes"]),
            "expected_chunks": expected_chunks,
        },
        "prerequisites": prereqs,
        "chunks": chunks_info,
        "location": {
            "verified": bool(prereqs["location_verified"]),
            "samples_count": samples_count,
        },
    }
