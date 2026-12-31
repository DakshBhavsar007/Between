"""
Proctoring Consent, Continuous Session Recording, Location & Event Endpoints
─────────────────────────────────────────────────────────────────────────────
Authenticated exclusively via @require_test_token (ApplicantRoundAttempt).
Ignores any client-supplied candidate_id, attempt_id, session_id, object_key,
or is_mock_test parameters.
Preserves full Phase 1 backward compatibility for consent and initial location.
"""

from datetime import timedelta
import json
import logging

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from api.models import (
    LocationMode,
    ProctoringConsent,
    ProctoringLocationSample,
    ProctoringRecording,
)
from api.services.proctoring_prerequisites import (
    check_attempt_deadline,
    evaluate_proctoring_prerequisites,
    get_round_policy_snapshot,
    validate_location_payload,
)
from api.services.proctoring_session_service import (
    CLIENT_EVENT_TYPES,
    FLUSH_GRACE_SECONDS,
    ProctoringServiceError,
    TERMINAL_SESSION_STATES,
    _record_event_with_replay,
    complete_session,
    get_candidate_session_status,
    haversine_meters,
    init_session,
    record_event,
    record_location_sample,
    start_session,
    upload_chunk,
    withdraw_consent,
)
from api.views.round_views import require_test_token
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)

MAX_CONSENT_BODY_BYTES = 8192
MAX_LOCATION_BODY_BYTES = 4096
MAX_EVENT_BODY_BYTES = 8192
MAX_SESSION_BODY_BYTES = 8192
MAX_COMPLETE_BODY_BYTES = 4096


def _get_client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


def _service_error_response(exc: ProctoringServiceError) -> JsonResponse:
    data = dict(exc.data) if isinstance(exc.data, dict) else {}
    data.setdefault("code", exc.code)
    data.setdefault("is_mock_test", False)
    return JsonResponse(
        {
            "success": False,
            "data": data,
            "error": exc.message,
        },
        status=exc.status_code,
    )


def _deadline_exceeded_response(message: str = "") -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": "deadline_exceeded", "expired": True, "is_mock_test": False},
            "error": message or "Assessment deadline has expired.",
        },
        status=403,
    )


def _consent_withdrawn_response() -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": "consent_withdrawn", "is_mock_test": False},
            "error": "Proctoring consent has been permanently withdrawn for this attempt.",
        },
        status=403,
    )


def _read_json_body(request, max_bytes: int, allow_empty: bool = False):
    raw = request.body or b""
    if len(raw) > max_bytes:
        return None, JsonResponse(
            {
                "success": False,
                "data": {"code": "payload_too_large", "is_mock_test": False},
                "error": "Request payload exceeds the maximum allowed size.",
            },
            status=413,
        )
    if not raw.strip() and allow_empty:
        return {}, None
    try:
        data = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None, JsonResponse(error_response("Invalid JSON"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid payload"), status=400)
    return data, None


def _check_location_sample_rate_limit(attempt) -> bool:
    """
    Best-effort per-attempt rate limiter for periodic GPS samples.
    Uses Redis when available; falls back to a DB count over the trailing 60s.
    Returns True if allowed, False if rate limit exceeded.
    """
    limit = max(1, int(getattr(settings, "PROCTORING_LOCATION_RATE_LIMIT_PER_MIN", 6)))
    try:
        from api.decorators import redis_client

        if redis_client is not None:
            bucket = int(timezone.now().timestamp()) // 60
            key = f"proctoring:loc_rate:{attempt.id}:{bucket}"
            count = redis_client.incr(key)
            if count == 1:
                redis_client.expire(key, 65)
            return int(count) <= limit
    except Exception:
        pass

    cutoff = timezone.now() - timedelta(seconds=60)
    recent_count = ProctoringLocationSample.objects.filter(
        attempt=attempt,
        created_at__gte=cutoff,
    ).count()
    return recent_count < limit


def _check_event_rate_limit(attempt) -> bool:
    """
    Best-effort per-attempt rate limiter for client-reported neutral events.
    Uses Redis when available; falls back to trailing 60s DB event count.
    """
    limit = max(5, int(getattr(settings, "PROCTORING_EVENT_RATE_LIMIT_PER_MIN", 60)))
    try:
        from api.decorators import redis_client

        if redis_client is not None:
            bucket = int(timezone.now().timestamp()) // 60
            key = f"proctoring:evt_rate:{attempt.id}:{bucket}"
            count = redis_client.incr(key)
            if count == 1:
                redis_client.expire(key, 65)
            return int(count) <= limit
    except Exception:
        pass

    from api.models import ProctoringEvent

    cutoff = timezone.now() - timedelta(seconds=60)
    recent_count = ProctoringEvent.objects.filter(
        attempt=attempt,
        created_at__gte=cutoff,
    ).count()
    return recent_count < limit


@csrf_exempt
@require_test_token
def record_proctoring_consent(request):
    """
    POST /api/v1/test/proctoring/consent
    Records an immutable versioned ProctoringConsent snapshot against request.attempt
    BEFORE browser geolocation/media permissions are requested.
    Also handles consent withdrawal when payload contains {"withdraw": true}.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    candidate = request.candidate

    data, err_resp = _read_json_body(request, MAX_CONSENT_BODY_BYTES)
    if err_resp is not None:
        return err_resp

    if data.get("withdraw") is True:
        try:
            result = withdraw_consent(
                attempt,
                candidate,
                note=str(data.get("note") or data.get("accommodation_note") or ""),
            )
            return JsonResponse(success_response(result), status=200)
        except ProctoringServiceError as exc:
            return _service_error_response(exc)
        except Exception as exc:
            logger.error("Proctoring consent withdrawal failed (%s)", type(exc).__name__)
            return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)

    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)

    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)

    existing_recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    if existing_recording is not None and existing_recording.session_state == "withdrawn":
        return _consent_withdrawn_response()

    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    prev = (
        ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=True)
        .order_by("-accepted_at")
        .first()
    )

    consent_camera = bool(data.get("consent_camera")) if "consent_camera" in data else bool(prev and prev.consent_camera)
    consent_microphone = (
        bool(data.get("consent_microphone")) if "consent_microphone" in data else bool(prev and prev.consent_microphone)
    )
    consent_location = (
        bool(data.get("consent_location")) if "consent_location" in data else bool(prev and prev.consent_location)
    )
    consent_recording = (
        bool(data.get("consent_recording")) if "consent_recording" in data else bool(prev and prev.consent_recording)
    )
    alternative_requested = bool(data.get("alternative_requested", False))
    accommodation_note = str(data.get("accommodation_note") or "").strip()[:500]

    if not any((consent_camera, consent_microphone, consent_location, consent_recording, alternative_requested)):
        return JsonResponse(error_response("At least one explicit consent selection is required."), status=400)

    consent = ProctoringConsent.objects.create(
        candidate=candidate,
        attempt=attempt,
        policy_version=snapshot["policy_version"],
        location_mode=snapshot["location_mode"],
        location_purpose=snapshot["location_purpose"],
        policy_snapshot=snapshot,
        consent_camera=consent_camera,
        consent_microphone=consent_microphone,
        consent_location=consent_location,
        consent_recording=consent_recording,
        alternative_requested=alternative_requested,
        accommodation_note=accommodation_note,
        ip_address=_get_client_ip(request),
        user_agent=str(request.META.get("HTTP_USER_AGENT") or "")[:500],
        accepted_at=timezone.now(),
    )

    try:
        record_event(
            attempt=attempt,
            recording=existing_recording,
            event_type="consent_recorded",
            severity="info",
            occurred_at=consent.accepted_at,
            details={
                "policy_version": snapshot["policy_version"],
                "consent_camera": consent_camera,
                "consent_microphone": consent_microphone,
                "consent_location": consent_location,
                "consent_recording": consent_recording,
                "alternative_requested": alternative_requested,
            },
        )
    except Exception as exc:
        logger.warning("Unable to record consent_recorded event (%s)", type(exc).__name__)

    status = evaluate_proctoring_prerequisites(attempt)
    status["consent_id"] = str(consent.id)
    status["consent_accepted_at"] = consent.accepted_at.isoformat()
    return JsonResponse(success_response(status), status=201)


@csrf_exempt
@require_test_token
def submit_proctoring_location(request):
    """
    POST /api/v1/test/proctoring/location
    Persists validated, rounded initial location metadata against request.attempt.
    Also records a ProctoringLocationSample and location_permission_granted event.
    Never logs or echoes raw coordinates back in the response.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    candidate = request.candidate
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)
    snapshot = get_round_policy_snapshot(attempt.round, candidate)
    mode = snapshot["location_mode"]

    if mode not in (LocationMode.REQUIRED_GPS.value, LocationMode.OPTIONAL_GPS.value):
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "location_not_enabled", "is_mock_test": False},
                "error": "Browser location verification is not enabled for this round.",
            },
            status=400,
        )

    latest_consent = (
        ProctoringConsent.objects.filter(attempt=attempt, withdrawn_at__isnull=True)
        .order_by("-accepted_at")
        .first()
    )
    if not latest_consent or not latest_consent.consent_location:
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "location_consent_required", "is_mock_test": False},
                "error": "Location consent must be recorded before submitting location coordinates.",
            },
            status=403,
        )

    data, err_resp = _read_json_body(request, MAX_LOCATION_BODY_BYTES)
    if err_resp is not None:
        return err_resp

    cleaned, validation_error = validate_location_payload(data)
    if validation_error:
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "invalid_location", "is_mock_test": False},
                "error": validation_error,
            },
            status=400,
        )

    now = timezone.now()

    if not _check_location_sample_rate_limit(attempt):
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "rate_limited", "is_mock_test": False},
                "error": "Too many location updates. Please wait before retrying.",
            },
            status=429,
        )

    retention_expires_at = now + timedelta(days=int(snapshot["retention_days"]))
    with transaction.atomic():
        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is None:
            recording = ProctoringRecording.objects.create(
                attempt=attempt,
                storage_backend="none",
                location_mode=mode,
                retention_expires_at=retention_expires_at,
            )
        if recording.deleted_at is not None:
            return JsonResponse(error_response("This recording session is no longer available."), status=409)
        if recording.session_state == "withdrawn":
            return _consent_withdrawn_response()
        if recording.session_state in TERMINAL_SESSION_STATES:
            return JsonResponse(error_response("This proctoring session has already ended."), status=409)

        recording.location_mode = mode
        # Preserve original anchor coordinates and retention_expires_at; compute drift from initial.
        if recording.initial_lat is None or recording.initial_lng is None:
            recording.initial_lat = cleaned["latitude"]
            recording.initial_lng = cleaned["longitude"]
            recording.initial_accuracy_m = cleaned["accuracy_m"]
        recording.latest_lat = cleaned["latitude"]
        recording.latest_lng = cleaned["longitude"]
        recording.latest_accuracy_m = cleaned["accuracy_m"]
        recording.location_drift_m = haversine_meters(
            recording.initial_lat, recording.initial_lng, cleaned["latitude"], cleaned["longitude"]
        )
        recording.location_history = []
        if recording.retention_expires_at is None:
            recording.retention_expires_at = retention_expires_at
        recording.last_heartbeat_at = now

        ProctoringLocationSample.objects.create(
            candidate=candidate,
            attempt=attempt,
            recording=recording,
            latitude=cleaned["latitude"],
            longitude=cleaned["longitude"],
            accuracy_m=cleaned["accuracy_m"],
            captured_at=cleaned["captured_at"],
            source="initial_verification",
        )
        recording.location_samples_count = ProctoringLocationSample.objects.filter(attempt=attempt).count()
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
                "location_history",
                "location_samples_count",
                "retention_expires_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )

    try:
        record_event(
            attempt=attempt,
            recording=recording,
            event_type="location_permission_granted",
            severity="info",
            occurred_at=cleaned["captured_at"],
            details={
                "accuracy_m": cleaned["accuracy_m"],
                "source": "initial_verification",
            },
        )
    except Exception as exc:
        logger.warning("Unable to record location_permission_granted event (%s)", type(exc).__name__)

    status = evaluate_proctoring_prerequisites(attempt)
    return JsonResponse(success_response(status), status=200)


@csrf_exempt
@require_test_token
def init_proctoring_session(request):
    """POST /api/v1/test/proctoring/session/init"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)

    data, err_resp = _read_json_body(request, MAX_SESSION_BODY_BYTES, allow_empty=True)
    if err_resp is not None:
        return err_resp

    try:
        result = init_session(
            attempt,
            request.candidate,
            browser_info=data.get("browser_info"),
        )
        return JsonResponse(success_response(result), status=200)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring session init failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@csrf_exempt
@require_test_token
def start_proctoring_session(request):
    """POST /api/v1/test/proctoring/session/start"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)

    data, err_resp = _read_json_body(request, MAX_SESSION_BODY_BYTES, allow_empty=True)
    if err_resp is not None:
        return err_resp

    raw_video_active = data.get("video_active")
    video_active = raw_video_active if isinstance(raw_video_active, bool) else None
    raw_audio_active = data.get("audio_active")
    audio_active = raw_audio_active if isinstance(raw_audio_active, bool) else None

    try:
        result = start_session(
            attempt,
            request.candidate,
            video_active=video_active,
            audio_active=audio_active,
        )
        return JsonResponse(success_response(result), status=200)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring session start failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@csrf_exempt
@require_test_token
def upload_proctoring_chunk(request):
    """POST /api/v1/test/proctoring/chunks (multipart/form-data)."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    recording_state = (
        ProctoringRecording.objects.filter(attempt=attempt)
        .values_list("session_state", flat=True)
        .first()
    )
    if recording_state == "withdrawn":
        return _consent_withdrawn_response()
    is_finalizing_flush = False
    if recording_state == "finalizing":
        lock_ref = attempt.submitted_at or attempt.locked_at
        if lock_ref is not None and timezone.now() <= lock_ref + timedelta(seconds=FLUSH_GRACE_SECONDS):
            is_finalizing_flush = True
    if not is_finalizing_flush:
        expired, exp_msg = check_attempt_deadline(attempt)
        if expired:
            return _deadline_exceeded_response(exp_msg)

    uploaded_file = request.FILES.get("file")
    if uploaded_file is None:
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "missing_file", "is_mock_test": False},
                "error": "Multipart media field 'file' is required.",
            },
            status=400,
        )

    try:
        snapshot = get_round_policy_snapshot(request.attempt.round, request.candidate)
        max_chunk_bytes = int(snapshot["max_chunk_bytes"])

        declared_size = getattr(uploaded_file, "size", None)
        if isinstance(declared_size, int) and declared_size > max_chunk_bytes:
            return JsonResponse(
                {
                    "success": False,
                    "data": {
                        "code": "chunk_too_large",
                        "max_chunk_bytes": max_chunk_bytes,
                        "is_mock_test": False,
                    },
                    "error": "Uploaded chunk exceeds the maximum allowed size.",
                },
                status=413,
            )

        raw_bytes = uploaded_file.read(max_chunk_bytes + 1)
        if len(raw_bytes) > max_chunk_bytes:
            return JsonResponse(
                {
                    "success": False,
                    "data": {
                        "code": "chunk_too_large",
                        "max_chunk_bytes": max_chunk_bytes,
                        "is_mock_test": False,
                    },
                    "error": "Uploaded chunk exceeds the maximum allowed size.",
                },
                status=413,
            )

        declared_mime = str(
            request.POST.get("mime_type") or getattr(uploaded_file, "content_type", "") or ""
        ).strip()
        idempotency_key = request.POST.get("idempotency_key") or request.headers.get("Idempotency-Key")
        sha256_claimed = request.POST.get("sha256") or request.POST.get("sha256_checksum")

        result = upload_chunk(
            attempt=request.attempt,
            candidate=request.candidate,
            media_kind=request.POST.get("media_kind", ""),
            chunk_index=request.POST.get("chunk_index"),
            raw_bytes=raw_bytes,
            declared_mime=declared_mime,
            idempotency_key=idempotency_key,
            sha256_claimed=sha256_claimed,
            started_at=request.POST.get("started_at"),
            ended_at=request.POST.get("ended_at"),
            duration_ms=request.POST.get("duration_ms", 0),
        )
        status_code = 200 if result.get("replayed") else 201
        return JsonResponse(success_response(result), status=status_code)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring chunk upload failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@csrf_exempt
@require_test_token
def submit_proctoring_location_sample(request):
    """POST /api/v1/test/proctoring/location/samples"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)

    data, err_resp = _read_json_body(request, MAX_LOCATION_BODY_BYTES)
    if err_resp is not None:
        return err_resp

    if not _check_location_sample_rate_limit(attempt):
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "rate_limited", "is_mock_test": False},
                "error": "Location sample rate limit exceeded. Please wait before retrying.",
            },
            status=429,
        )

    try:
        idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
        result = record_location_sample(
            attempt,
            request.candidate,
            data,
            idempotency_key=idempotency_key,
        )
        status_code = 200 if result.get("replayed") else 201
        return JsonResponse(success_response(result), status=status_code)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring location sample failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@csrf_exempt
@require_test_token
def record_proctoring_event(request):
    """POST /api/v1/test/proctoring/events"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    data, err_resp = _read_json_body(request, MAX_EVENT_BODY_BYTES)
    if err_resp is not None:
        return err_resp

    attempt = request.attempt
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    expired, exp_msg = check_attempt_deadline(attempt)
    if expired:
        return _deadline_exceeded_response(exp_msg)

    raw_event_type = str(data.get("event_type") or "").strip()
    if raw_event_type not in CLIENT_EVENT_TYPES:
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "invalid_event_type", "is_mock_test": False},
                "error": "Unsupported or server-reserved proctoring event_type.",
            },
            status=400,
        )

    if not _check_event_rate_limit(attempt):
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "rate_limited", "is_mock_test": False},
                "error": "Too many proctoring events reported. Please slow down.",
            },
            status=429,
        )

    try:
        recording = ProctoringRecording.objects.filter(attempt=attempt).first()
        if recording is not None and recording.deleted_at is not None:
            return JsonResponse(error_response("This recording session is no longer available."), status=409)
        if recording is not None and recording.session_state == "withdrawn":
            return _consent_withdrawn_response()
        if recording is not None and recording.session_state in TERMINAL_SESSION_STATES:
            return JsonResponse(error_response("This proctoring session has already ended."), status=409)
        idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
        event, replayed = _record_event_with_replay(
            attempt=attempt,
            recording=recording,
            event_type=raw_event_type,
            occurred_at=data.get("occurred_at"),
            duration_ms=data.get("duration_ms"),
            details=data.get("details"),
            idempotency_key=idempotency_key,
        )
        payload = {
            "is_mock_test": False,
            "replayed": replayed,
            "event_id": str(event.id),
            "event_type": event.event_type,
            "severity": event.severity,
            "occurred_at": event.occurred_at.isoformat(),
        }
        return JsonResponse(success_response(payload), status=200 if replayed else 201)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring event recording failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@csrf_exempt
@require_test_token
def complete_proctoring_session(request):
    """POST /api/v1/test/proctoring/session/complete"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    data, err_resp = _read_json_body(request, MAX_COMPLETE_BODY_BYTES, allow_empty=True)
    if err_resp is not None:
        return err_resp

    try:
        result = complete_session(
            request.attempt,
            request.candidate,
            reason=str(data.get("reason") or "submitted"),
            expected_video_chunks=data.get("expected_video_chunks"),
            expected_audio_chunks=data.get("expected_audio_chunks"),
            had_interruptions=data.get("had_interruptions") is True,
            recorder_unavailable=data.get("recorder_unavailable") is True,
            failed_chunks_count=data.get("failed_chunks_count"),
            pending_chunks_count=data.get("pending_chunks_count"),
        )
        return JsonResponse(success_response(result), status=200)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring session complete failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)


@require_test_token
def get_proctoring_session_status(request):
    """GET /api/v1/test/proctoring/session/status"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        result = get_candidate_session_status(request.attempt, request.candidate)
        return JsonResponse(success_response(result), status=200)
    except ProctoringServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        logger.error("Proctoring session status failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An unexpected proctoring error occurred."), status=500)
