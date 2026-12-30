"""
Phase 1 Minimal Proctoring Consent & Location Endpoints
───────────────────────────────────────────────────────
Authenticated exclusively via @require_test_token (ApplicantRoundAttempt).
Ignores any client-supplied candidate_id, attempt_id, or is_mock_test parameters.
No video/audio recording uploads or R2 storage logic here (deferred to Phases 4-5).
"""

from datetime import timedelta
import json
import logging

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from api.models import LocationMode, ProctoringConsent, ProctoringRecording
from api.services.proctoring_prerequisites import (
    evaluate_proctoring_prerequisites,
    get_round_policy_snapshot,
    validate_location_payload,
)
from api.views.round_views import require_test_token
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)


def _get_client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


@csrf_exempt
@require_test_token
def record_proctoring_consent(request):
    """
    POST /api/v1/test/proctoring/consent
    Records an immutable versioned ProctoringConsent snapshot against request.attempt
    BEFORE browser geolocation/media permissions are requested.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    candidate = request.candidate
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    if not isinstance(data, dict):
        return JsonResponse(error_response("Invalid payload"), status=400)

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
    Requires prior server-side location consent and avoids unnecessary location history.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    candidate = request.candidate
    if attempt.locked_at is not None or attempt.status in ("submitted", "completed", "evaluated"):
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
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

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse(error_response("Invalid JSON"), status=400)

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

    retention_expires_at = timezone.now() + timedelta(days=int(snapshot["retention_days"]))
    recording, _ = ProctoringRecording.objects.get_or_create(
        attempt=attempt,
        defaults={
            "storage_backend": "none",
            "location_mode": mode,
            "retention_expires_at": retention_expires_at,
        },
    )

    recording.location_mode = mode
    # Store only minimum rounded coordinates needed for verification (no history trail here).
    recording.initial_lat = cleaned["latitude"]
    recording.initial_lng = cleaned["longitude"]
    recording.initial_accuracy_m = cleaned["accuracy_m"]
    recording.latest_lat = cleaned["latitude"]
    recording.latest_lng = cleaned["longitude"]
    recording.latest_accuracy_m = cleaned["accuracy_m"]
    recording.location_history = []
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
            "location_history",
            "retention_expires_at",
            "updated_at",
        ]
    )

    status = evaluate_proctoring_prerequisites(attempt)
    return JsonResponse(success_response(status), status=200)
