"""
Admin Assessment Invitation Lifecycle APIs (Phase 3L)
─────────────────────────────────────────────────────
Endpoints for Integrator to wire into `backend/api/urls.py`:
- `GET  /api/v1/admin/recruitment/invitations`                       -> admin_invitations.admin_invitations_root
- `POST /api/v1/admin/recruitment/invitations`                       -> admin_invitations.admin_invitations_root
- `POST /api/v1/admin/recruitment/invitations/<str:attempt_id>/resend` -> admin_invitations.admin_invitation_resend
- `POST /api/v1/admin/recruitment/invitations/<str:attempt_id>/revoke` -> admin_invitations.admin_invitation_revoke

RBAC:
- GET list : super_admin, hiring_manager, reviewer (support_admin denied 403)
- POST issue / resend / revoke : super_admin, hiring_manager (reviewer & support_admin denied 403)

Security guarantees:
- Actor identity is derived strictly from the JWT-verified request (`request.admin_email`, `request.admin_role`).
- Raw invitation tokens and assessment URLs are returned ONCE ONLY on initial issue or resend rotation.
- Audit logs record `token_prefix` ONLY — never raw tokens, `access_token`, or `token_hash`.
- Soft-deleted candidates and `human_interview` rounds are rejected cleanly.
"""

import json
import logging
import uuid

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.decorators import require_admin_role
from api.models import AdminAuditLog, ApplicantRoundAttempt, Candidate, RoundType, SessionRound
from api.services.assessment_invitation_service import (
    DEFAULT_INVITATION_EXPIRY_DAYS,
    InvitationServiceError,
    build_assessment_url,
    build_invitation_payload,
    issue_round_invitation,
    resend_round_invitation,
    revoke_round_invitation,
    validate_expiry_days,
)
from api.services.candidate_pipeline_service import MANAGE_ROLES
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)


def _get_actor(request):
    return (
        getattr(request, "admin_email", "unknown"),
        getattr(request, "admin_role", "unknown"),
    )


def _client_ip(request) -> str:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


def _parse_json(request) -> dict:
    raw = request.body or b""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError, TypeError):
        raise InvitationServiceError("Invalid JSON body.", 400, "invalid_json")
    if not isinstance(data, dict):
        raise InvitationServiceError("Request body must be a JSON object.", 400, "invalid_payload")
    return data


def _parse_uuid(raw_value, field_name: str, required: bool = True):
    cleaned = str(raw_value or "").strip()
    if not cleaned:
        if required:
            raise InvitationServiceError(f"{field_name} is required.", 400, "missing_field")
        return None
    try:
        return uuid.UUID(cleaned)
    except (ValueError, TypeError, AttributeError):
        raise InvitationServiceError(f"Invalid {field_name}.", 400, "invalid_uuid")


def _err_resp(exc: InvitationServiceError) -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": exc.code},
            "error": exc.message,
        },
        status=exc.status_code,
    )


def _audit(request, action: str, target_id: str = "", details: dict = None):
    actor_email, actor_role = _get_actor(request)
    try:
        AdminAuditLog.objects.create(
            admin_email=actor_email,
            admin_role=actor_role,
            action=action,
            target_type="assessment_attempt",
            target_id=str(target_id)[:255],
            details=details or {},
            ip_address=_client_ip(request),
        )
    except Exception as exc:
        logger.warning("Failed to write invitation audit log (%s)", type(exc).__name__)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def admin_invitations_root(request):
    """
    GET  /api/v1/admin/recruitment/invitations — list invitations (never exposes tokens/hashes).
    POST /api/v1/admin/recruitment/invitations — issue a single-round invitation (one-time token).
    """
    if request.method == "GET":
        try:
            candidate_uuid = _parse_uuid(request.GET.get("candidate_id"), "candidate_id", required=False)
            session_uuid = _parse_uuid(request.GET.get("session_id"), "session_id", required=False)
            round_uuid = _parse_uuid(request.GET.get("round_id"), "round_id", required=False)
        except InvitationServiceError as exc:
            return _err_resp(exc)

        qs = (
            ApplicantRoundAttempt.objects.select_related("candidate", "round", "round__session")
            .filter(candidate__deleted_at__isnull=True)
            .order_by("-token_expires_at", "-id")
        )
        if candidate_uuid:
            qs = qs.filter(candidate_id=candidate_uuid)
        if session_uuid:
            qs = qs.filter(round__session_id=session_uuid)
        if round_uuid:
            qs = qs.filter(round_id=round_uuid)

        invitations = []
        for att in qs[:200]:
            if str(att.candidate.session_id) != str(att.round.session_id):
                continue
            invitations.append(build_invitation_payload(att))

        return JsonResponse(
            success_response({
                "invitations": invitations,
                "total": len(invitations),
            })
        )

    if request.method == "POST":
        _actor_email, actor_role = _get_actor(request)
        if actor_role not in MANAGE_ROLES:
            _audit(request, "invitation_issue_denied", details={"path": request.path})
            return JsonResponse(
                error_response("Only super_admin or hiring_manager can issue invitations."),
                status=403,
            )

        try:
            data = _parse_json(request)
            candidate_uuid = _parse_uuid(data.get("candidate_id"), "candidate_id", required=True)
            round_uuid = _parse_uuid(data.get("round_id"), "round_id", required=True)
            session_uuid = _parse_uuid(data.get("session_id"), "session_id", required=False)
            expires_in_days = validate_expiry_days(
                data.get("expires_in_days"), default=DEFAULT_INVITATION_EXPIRY_DAYS
            )
        except InvitationServiceError as exc:
            return _err_resp(exc)

        candidate = Candidate.objects.filter(id=candidate_uuid, deleted_at__isnull=True).first()
        if candidate is None:
            return JsonResponse(error_response("Candidate not found."), status=404)

        session_round = SessionRound.objects.filter(id=round_uuid).first()
        if session_round is None:
            return JsonResponse(error_response("Session round not found."), status=404)

        if session_uuid is not None and (
            str(candidate.session_id) != str(session_uuid)
            or str(session_round.session_id) != str(session_uuid)
        ):
            return JsonResponse(
                {
                    "success": False,
                    "data": {"code": "session_mismatch"},
                    "error": "Candidate and round do not match the specified session.",
                },
                status=400,
            )

        if str(session_round.session_id) != str(candidate.session_id):
            return JsonResponse(
                {
                    "success": False,
                    "data": {"code": "session_mismatch"},
                    "error": "Candidate and round must belong to the same session.",
                },
                status=400,
            )

        if session_round.round_type == RoundType.HUMAN_INTERVIEW:
            return JsonResponse(
                {
                    "success": False,
                    "data": {"code": "unsupported_round_type"},
                    "error": "Human interview rounds use Interview scheduling rather than assessment invitation links.",
                },
                status=400,
            )

        try:
            attempt, raw_token_once, created = issue_round_invitation(
                candidate, session_round, expires_in_days=expires_in_days
            )
        except ValueError as exc:
            return JsonResponse(error_response(str(exc)), status=400)

        payload = build_invitation_payload(attempt)
        if not created or not raw_token_once:
            return JsonResponse(
                {
                    "success": False,
                    "data": {
                        "code": "already_issued",
                        "already_issued": True,
                        "invitation": payload,
                    },
                    "error": "An invitation has already been issued for this candidate and round. Use resend to rotate the link.",
                },
                status=409,
            )

        _audit(
            request,
            "invitation_issued",
            target_id=str(attempt.id),
            details={
                "candidate_id": str(candidate.id),
                "session_id": str(session_round.session_id),
                "round_id": str(session_round.id),
                "round_type": session_round.round_type,
                "token_prefix": attempt.token_prefix or "",
                "expires_in_days": expires_in_days,
                "token_expires_at": attempt.token_expires_at.isoformat() if attempt.token_expires_at else None,
            },
        )
        return JsonResponse(
            success_response({
                "invitation": payload,
                "raw_token": raw_token_once,
                "assessment_url": build_assessment_url(raw_token_once),
                "already_issued": False,
            }),
            status=201,
        )

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def admin_invitation_resend(request, attempt_id):
    """POST /api/v1/admin/recruitment/invitations/<attempt_id>/resend — rotate token and return one-time link."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    actor_email, _actor_role = _get_actor(request)
    try:
        data = _parse_json(request)
        expires_in_days = validate_expiry_days(
            data.get("expires_in_days"), default=DEFAULT_INVITATION_EXPIRY_DAYS
        )
        reason = str(data.get("reason") or "").strip()[:255]
        attempt, raw_token, assessment_url = resend_round_invitation(
            attempt_id,
            expires_in_days=expires_in_days,
            reason=reason,
            actor_email=actor_email,
        )
    except InvitationServiceError as exc:
        return _err_resp(exc)

    _audit(
        request,
        "invitation_resent",
        target_id=str(attempt.id),
        details={
            "candidate_id": str(attempt.candidate_id),
            "session_id": str(attempt.round.session_id),
            "round_id": str(attempt.round_id),
            "round_type": attempt.round.round_type,
            "token_prefix": attempt.token_prefix or "",
            "expires_in_days": expires_in_days,
            "token_expires_at": attempt.token_expires_at.isoformat() if attempt.token_expires_at else None,
            "reason": reason,
        },
    )
    return JsonResponse(
        success_response({
            "invitation": build_invitation_payload(attempt),
            "raw_token": raw_token,
            "assessment_url": assessment_url,
        })
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def admin_invitation_revoke(request, attempt_id):
    """POST /api/v1/admin/recruitment/invitations/<attempt_id>/revoke — revoke an active invitation."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    actor_email, _actor_role = _get_actor(request)
    try:
        data = _parse_json(request)
        reason = str(data.get("reason") or "").strip()[:255]
        attempt = revoke_round_invitation(
            attempt_id,
            reason=reason,
            actor_email=actor_email,
        )
    except InvitationServiceError as exc:
        return _err_resp(exc)

    _audit(
        request,
        "invitation_revoked",
        target_id=str(attempt.id),
        details={
            "candidate_id": str(attempt.candidate_id),
            "session_id": str(attempt.round.session_id),
            "round_id": str(attempt.round_id),
            "round_type": attempt.round.round_type,
            "token_prefix": attempt.token_prefix or "",
            "reason": attempt.token_revoked_reason or reason,
        },
    )
    return JsonResponse(
        success_response({
            "invitation": build_invitation_payload(attempt),
        })
    )
