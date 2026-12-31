"""
Phase 1 Minimal Proctoring Consent, GPS Validation & Enforcement Helpers
────────────────────────────────────────────────────────────────────────
Provides:
- Server-authoritative policy snapshot derivation (location_mode defaults to required_gps).
- Strict location payload validation (finite coordinates, non-zero positive accuracy,
  freshness window, maximum acceptable accuracy threshold, 3-decimal rounding).
- Server-side `require_proctoring_prerequisites` guard applied to all recruitment
  assessment read/run/submit/finalize endpoints.
- Authorized server-side accommodation waiver check (never trusts client flags).
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from functools import wraps
import math
from typing import Dict, List, Optional, Tuple

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone

from api.models import (
    LocationMode,
    ProctoringConsent,
    ProctoringLocationSample,
    ProctoringRecording,
    VALID_LOCATION_MODES,
)
from models.schemas import error_response

PROCTORING_POLICY_VERSION = "2026-12-v1"
MAX_LOCATION_AGE_SECONDS = 120
MAX_FUTURE_SKEW_SECONDS = 30
MAX_ACCEPTABLE_ACCURACY_METERS = 5000.0
COORDINATE_ROUNDING_DECIMALS = 3  # ~111m latitude-grid resolution
AUTHORIZED_WAIVER_ROLES = frozenset({"super_admin", "admin", "hiring_manager"})

DEFAULT_LOCATION_PURPOSE = (
    "Minimum rounded location coordinates are verified once before the assessment "
    "for recruitment eligibility and integrity review by authorized admins. "
    "Location verification is not proof of identity and is never automatic evidence of cheating."
)
DEFAULT_LOCATION_ALTERNATIVE = (
    "If your device cannot share location or you need an accessibility accommodation, "
    "contact support@between.indevs.in before starting the assessment."
)


def is_location_waived(candidate) -> bool:
    """
    Allow a location waiver ONLY when explicitly stored server-side on
    Candidate.accommodations and authorized by an eligible admin role.
    """
    accommodations = getattr(candidate, "accommodations", None)
    if not isinstance(accommodations, dict):
        return False
    if accommodations.get("waive_location") is not True:
        return False
    auth_by = str(accommodations.get("waive_location_authorized_by") or "").strip()
    auth_role = str(accommodations.get("waive_location_authorized_role") or "").strip().lower()
    return bool(auth_by) and auth_role in AUTHORIZED_WAIVER_ROLES


def _safe_positive_int(value, fallback: int, minimum: int = 1, maximum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        result = fallback
    elif value < minimum:
        result = fallback
    else:
        result = value
    if maximum is not None and result > maximum:
        result = maximum
    return result


def get_round_policy_snapshot(session_round, candidate=None) -> Dict[str, object]:
    """Return a normalized server-authoritative policy snapshot for a recruitment round."""
    raw = getattr(session_round, "proctoring_policy", None)
    policy = raw if isinstance(raw, dict) else {}

    mode = str(policy.get("location_mode") or LocationMode.REQUIRED_GPS.value).strip().lower()
    if mode not in VALID_LOCATION_MODES:
        mode = LocationMode.REQUIRED_GPS.value

    default_retention = int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30))
    retention_days = _safe_positive_int(policy.get("retention_days"), default_retention, minimum=1)

    default_chunk_seconds = _safe_positive_int(
        getattr(settings, "PROCTORING_CHUNK_SECONDS", 30), 30, minimum=5, maximum=300
    )
    chunk_seconds = _safe_positive_int(
        policy.get("chunk_seconds"), default_chunk_seconds, minimum=5, maximum=300
    )

    default_gps_interval = _safe_positive_int(
        getattr(settings, "PROCTORING_GPS_INTERVAL_SECONDS", None)
        or getattr(settings, "PROCTORING_GPS_SAMPLING_INTERVAL_SECONDS", 60),
        60,
        minimum=10,
        maximum=3600,
    )
    gps_sampling_interval_seconds = _safe_positive_int(
        policy.get("gps_sampling_interval_seconds"), default_gps_interval, minimum=10, maximum=3600
    )

    default_video_bps = _safe_positive_int(
        getattr(settings, "PROCTORING_VIDEO_BPS", 160000), 160000, minimum=16000, maximum=5_000_000
    )
    raw_video_bps = policy.get("video_bps") if "video_bps" in policy else policy.get("max_video_bps")
    video_bps = _safe_positive_int(raw_video_bps, default_video_bps, minimum=16000, maximum=5_000_000)

    default_audio_bps = _safe_positive_int(
        getattr(settings, "PROCTORING_AUDIO_BPS", 32000), 32000, minimum=8000, maximum=512_000
    )
    raw_audio_bps = policy.get("audio_bps") if "audio_bps" in policy else policy.get("max_audio_bps")
    audio_bps = _safe_positive_int(raw_audio_bps, default_audio_bps, minimum=8000, maximum=512_000)

    raw_max_chunk_bytes = policy.get("max_chunk_bytes")
    settings_max_chunk_bytes = getattr(settings, "PROCTORING_MAX_CHUNK_BYTES", None)
    if not isinstance(raw_max_chunk_bytes, bool) and isinstance(raw_max_chunk_bytes, int) and raw_max_chunk_bytes > 0:
        max_chunk_bytes = min(raw_max_chunk_bytes, 50 * 1024 * 1024)
    elif (
        not isinstance(settings_max_chunk_bytes, bool)
        and isinstance(settings_max_chunk_bytes, int)
        and settings_max_chunk_bytes > 0
    ):
        max_chunk_bytes = min(settings_max_chunk_bytes, 50 * 1024 * 1024)
    else:
        from api.services.storage_status import calculate_recording_quota

        duration_minutes = max(1, int(getattr(session_round, "time_limit_minutes", 30) or 30))
        quota = calculate_recording_quota(
            duration_minutes=duration_minutes,
            video_bps=video_bps,
            audio_bps=audio_bps,
            chunk_seconds=chunk_seconds,
        )
        max_chunk_bytes = int(quota["max_chunk_bytes"])

    return {
        "policy_version": PROCTORING_POLICY_VERSION,
        "location_mode": mode,
        "location_purpose": str(policy.get("location_purpose") or "").strip() or DEFAULT_LOCATION_PURPOSE,
        "location_alternative": str(policy.get("location_alternative") or "").strip() or DEFAULT_LOCATION_ALTERNATIVE,
        "retention_days": retention_days,
        "coordinate_rounding_decimals": COORDINATE_ROUNDING_DECIMALS,
        "require_camera": bool(policy.get("require_camera", True)),
        "require_microphone": bool(policy.get("require_microphone", True)),
        "location_waived": is_location_waived(candidate) if candidate is not None else False,
        "chunk_seconds": chunk_seconds,
        "gps_sampling_interval_seconds": gps_sampling_interval_seconds,
        "max_chunk_bytes": max_chunk_bytes,
        "video_bps": video_bps,
        "audio_bps": audio_bps,
    }


def parse_capture_timestamp(raw_timestamp) -> Optional[datetime]:
    """Parse browser position.timestamp (epoch ms or ISO-8601 string) to aware UTC datetime."""
    if raw_timestamp is None or isinstance(raw_timestamp, bool):
        return None
    if isinstance(raw_timestamp, (int, float)):
        if not math.isfinite(raw_timestamp) or raw_timestamp <= 0:
            return None
        # Browser position.timestamp is milliseconds since epoch.
        seconds = float(raw_timestamp) / 1000.0 if raw_timestamp > 1e11 else float(raw_timestamp)
        try:
            return datetime.fromtimestamp(seconds, tz=dt_timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(raw_timestamp, str):
        text = raw_timestamp.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=dt_timezone.utc)
            return dt.astimezone(dt_timezone.utc)
        except ValueError:
            return None
    return None


def validate_location_payload(data: dict) -> Tuple[Optional[dict], Optional[str]]:
    """
    Strictly validate latitude, longitude, accuracy, and captured_at.
    Returns (cleaned_dict, None) on success or (None, error_message) on failure.
    """
    if not isinstance(data, dict):
        return None, "Invalid location payload."

    lat = data.get("latitude")
    lng = data.get("longitude")
    accuracy = data.get("accuracy")
    raw_ts = data.get("captured_at")

    if isinstance(lat, bool) or not isinstance(lat, (int, float)) or not math.isfinite(lat):
        return None, "Valid finite latitude is required."
    if isinstance(lng, bool) or not isinstance(lng, (int, float)) or not math.isfinite(lng):
        return None, "Valid finite longitude is required."
    if lat < -90.0 or lat > 90.0:
        return None, "Latitude must be between -90 and 90."
    if lng < -180.0 or lng > 180.0:
        return None, "Longitude must be between -180 and 180."
    if lat == 0.0 and lng == 0.0:
        return None, "Unusable coordinates (0, 0) rejected. Please retry location access."

    if isinstance(accuracy, bool) or not isinstance(accuracy, (int, float)) or not math.isfinite(accuracy):
        return None, "Reported location accuracy is missing or invalid."
    if accuracy <= 0.0:
        return None, "Location accuracy must be greater than 0 meters."
    if accuracy > MAX_ACCEPTABLE_ACCURACY_METERS:
        return (
            None,
            f"Reported location accuracy (±{int(round(accuracy))}m) exceeds the maximum allowed threshold "
            f"(±{int(MAX_ACCEPTABLE_ACCURACY_METERS)}m). Enable Wi-Fi/location services and retry.",
        )

    captured_at = parse_capture_timestamp(raw_ts)
    if captured_at is None:
        return None, "A valid browser location timestamp is required."

    now = timezone.now().astimezone(dt_timezone.utc)
    age_seconds = (now - captured_at).total_seconds()
    if age_seconds > MAX_LOCATION_AGE_SECONDS:
        return None, "Location reading is stale. Please retry to capture a fresh reading."
    if age_seconds < -MAX_FUTURE_SKEW_SECONDS:
        return None, "Location timestamp is invalid (in the future). Check device clock and retry."

    rounded_lat = round(float(lat), COORDINATE_ROUNDING_DECIMALS)
    rounded_lng = round(float(lng), COORDINATE_ROUNDING_DECIMALS)
    cleaned_accuracy = round(float(accuracy), 1)

    return {
        "latitude": rounded_lat,
        "longitude": rounded_lng,
        "accuracy_m": cleaned_accuracy,
        "captured_at": captured_at,
    }, None


def check_attempt_deadline(
    attempt,
    now=None,
    extra_grace_seconds: int = 0,
) -> Tuple[bool, Optional[str]]:
    """
    Enforce the real recruitment assessment deadline across:
      - attempt.started_at + timedelta(minutes=round.time_limit_minutes) + grace
      - round.deadline_at + grace
      - attempt.deadline_at + grace
    where grace = max(0, round.late_grace_seconds) + max(0, extra_grace_seconds).

    Returns (is_expired, error_message). Returns (False, None) when within window.
    """
    check_at = now or timezone.now()
    sr = getattr(attempt, "round", None)
    grace_seconds = max(0, int(getattr(sr, "late_grace_seconds", 0) or 0)) + max(
        0, int(extra_grace_seconds or 0)
    )
    time_limit_minutes = int(getattr(sr, "time_limit_minutes", 0) or 0)
    if getattr(attempt, "started_at", None) is not None and time_limit_minutes > 0:
        elapsed_limit = attempt.started_at + timedelta(
            minutes=time_limit_minutes, seconds=grace_seconds
        )
        if check_at > elapsed_limit:
            return True, "Assessment time limit has expired."

    round_deadline = getattr(sr, "deadline_at", None)
    if round_deadline is not None and check_at > (round_deadline + timedelta(seconds=grace_seconds)):
        return True, "Assessment round deadline has passed."

    attempt_deadline = getattr(attempt, "deadline_at", None)
    if attempt_deadline is not None and check_at > (attempt_deadline + timedelta(seconds=grace_seconds)):
        return True, "This assessment attempt has expired."

    return False, None


def _has_valid_stored_location(recording: Optional[ProctoringRecording]) -> bool:
    if not recording or recording.deleted_at is not None:
        return False
    lat = recording.initial_lat
    lng = recording.initial_lng
    acc = recording.initial_accuracy_m
    if lat is None or lng is None or acc is None:
        return False
    if not (math.isfinite(lat) and math.isfinite(lng) and math.isfinite(acc)):
        return False
    if lat < -90.0 or lat > 90.0 or lng < -180.0 or lng > 180.0:
        return False
    if lat == 0.0 and lng == 0.0:
        return False
    if acc <= 0.0 or acc > MAX_ACCEPTABLE_ACCURACY_METERS:
        return False
    return True


def evaluate_proctoring_prerequisites(attempt) -> Dict[str, object]:
    """
    Compute server-authoritative prerequisite status for a real recruitment attempt.
    Always returns is_mock_test=False.
    """
    snapshot = get_round_policy_snapshot(attempt.round, attempt.candidate)
    latest_consent = (
        ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=True)
        .order_by("-accepted_at")
        .first()
    )
    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    recording_withdrawn = bool(recording is not None and recording.session_state == "withdrawn")

    require_camera = snapshot["require_camera"]
    require_mic = snapshot["require_microphone"]
    requires_gps = snapshot["location_mode"] == LocationMode.REQUIRED_GPS.value and not snapshot["location_waived"]

    camera_consent_ok = bool(latest_consent and latest_consent.consent_camera)
    mic_consent_ok = bool(latest_consent and latest_consent.consent_microphone)
    media_consent_ok = bool(
        latest_consent
        and (not require_camera or camera_consent_ok)
        and (not require_mic or mic_consent_ok)
    )
    location_consent_ok = bool(latest_consent and latest_consent.consent_location)
    location_verified = _has_valid_stored_location(recording)

    missing: List[str] = []
    if recording_withdrawn:
        missing.append("consent_withdrawn")
    if (require_camera or require_mic) and not media_consent_ok:
        missing.append("media_consent")
    if requires_gps:
        if not location_consent_ok:
            missing.append("location_consent")
        if not location_verified:
            missing.append("location_verification")

    # Do not echo stored lat/lng coordinates back in assessment API payloads;
    # return only non-coordinate verification status metadata.
    location_summary = None
    if location_verified and recording is not None:
        initial_sample = (
            ProctoringLocationSample.objects.filter(attempt=attempt)
            .order_by("captured_at")
            .values("captured_at")
            .first()
        )
        captured_dt = (
            initial_sample["captured_at"]
            if initial_sample and initial_sample.get("captured_at")
            else (recording.recording_started_at or recording.updated_at)
        )
        location_summary = {
            "accuracy_m": recording.initial_accuracy_m,
            "captured_at": captured_dt.isoformat() if captured_dt else None,
        }

    return {
        "is_mock_test": False,
        "policy_version": snapshot["policy_version"],
        "location_mode": snapshot["location_mode"],
        "location_purpose": snapshot["location_purpose"],
        "location_alternative": snapshot["location_alternative"],
        "retention_days": snapshot["retention_days"],
        "coordinate_rounding_decimals": snapshot["coordinate_rounding_decimals"],
        "require_camera": require_camera,
        "require_microphone": require_mic,
        "chunk_seconds": snapshot["chunk_seconds"],
        "gps_interval_seconds": snapshot["gps_sampling_interval_seconds"],
        "gps_sampling_interval_seconds": snapshot["gps_sampling_interval_seconds"],
        "location_waived": snapshot["location_waived"],
        "requires_location_gps": requires_gps,
        "consent_withdrawn": recording_withdrawn,
        "camera_consent_recorded": camera_consent_ok,
        "microphone_consent_recorded": mic_consent_ok,
        "media_consent_recorded": media_consent_ok,
        "location_consent_recorded": location_consent_ok,
        "location_verified": location_verified,
        "location_summary": location_summary,
        "missing_requirements": missing,
        "prerequisites_satisfied": len(missing) == 0,
    }


def require_proctoring_prerequisites(view_func):
    """
    Server-side enforcement guard placed inside @require_test_token.
    Blocks direct API access to questions, code runs, submissions, and interview
    finalization until required consent and GPS verification are persisted server-side.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        attempt = getattr(request, "attempt", None)
        if attempt is None:
            return JsonResponse(error_response("Missing test attempt context"), status=401)

        status = evaluate_proctoring_prerequisites(attempt)
        if not status["prerequisites_satisfied"]:
            return JsonResponse(
                {
                    "success": False,
                    "data": {
                        "code": "proctoring_requirements_incomplete",
                        "is_mock_test": False,
                        "missing_requirements": status["missing_requirements"],
                        "location_mode": status["location_mode"],
                        "prerequisites": status,
                    },
                    "error": (
                        "Proctoring consent and required location verification must be "
                        "completed before accessing this assessment."
                    ),
                },
                status=403,
            )

        request.proctoring_status = status
        return view_func(request, *args, **kwargs)

    return _wrapped
