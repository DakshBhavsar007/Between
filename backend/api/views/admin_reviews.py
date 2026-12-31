"""
Admin Assessment Review & Result Release APIs (Phase 3B)
────────────────────────────────────────────────────────
RBAC:
- super_admin / hiring_manager : view, evaluate, approve-release, reject-release, send-email
- reviewer                     : view queue/detail/history, mark-evaluated (403 on release/email)
- support_admin                : denied (403)

Never trusts client-supplied actor identity, role, status="evaluated", or release_state.
"""

import json
import logging

from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.decorators import require_admin_role
from api.models import AdminAuditLog, ApplicantRoundAttempt, Session
from api.services.assessment_invitation_service import SUBMITTED_STATUSES
from api.services.assessment_result_release_service import (
    RELEASE_ROLES,
    ResultReleaseError,
    VALID_BUCKETS,
    approve_result_release,
    compute_queue_bucket,
    get_attempt_review_history,
    manual_verify_coding_attempt,
    mark_attempt_evaluated,
    reconcile_email_delivery,
    reject_result_release,
    send_approved_result_email,
    serialize_review_detail,
    serialize_review_summary,
    validate_attempt_uuid,
)
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)


def _client_ip(request) -> str:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


def _audit_denied(request, action: str, target_id: str = ""):
    try:
        AdminAuditLog.objects.create(
            admin_email=getattr(request, "admin_email", "unknown"),
            admin_role=getattr(request, "admin_role", "unknown"),
            action=action,
            target_type="assessment_attempt",
            target_id=str(target_id)[:255],
            details={"path": request.path},
            ip_address=_client_ip(request),
        )
    except Exception:
        pass


def _err_resp(exc: ResultReleaseError) -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": exc.code, **(exc.data or {})},
            "error": exc.message,
        },
        status=exc.status_code,
    )


def _parse_json(request) -> dict:
    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        raise ResultReleaseError("Invalid JSON body.", 400, "invalid_json")
    if not isinstance(data, dict):
        raise ResultReleaseError("Request body must be a JSON object.", 400, "invalid_payload")
    return data


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def reviews_list(request):
    """GET /api/v1/admin/recruitment/reviews — paginated review queue + bucket counts."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    qs = (
        ApplicantRoundAttempt.objects.select_related(
            "candidate", "round", "round__session", "round__session__company"
        )
        .filter(
            candidate__deleted_at__isnull=True,
            status__in=list(SUBMITTED_STATUSES),
        )
        .order_by("-submitted_at", "-id")
    )

    session_id = (request.GET.get("session_id") or "").strip()
    if session_id:
        try:
            session_id = validate_attempt_uuid(session_id, "session_id")
        except ResultReleaseError as exc:
            return _err_resp(exc)
        qs = qs.filter(round__session_id=session_id)

    candidate_id = (request.GET.get("candidate_id") or "").strip()
    if candidate_id:
        try:
            candidate_id = validate_attempt_uuid(candidate_id, "candidate_id")
        except ResultReleaseError as exc:
            return _err_resp(exc)
        qs = qs.filter(candidate_id=candidate_id)

    round_type = (request.GET.get("round_type") or "").strip().lower()
    if round_type:
        if round_type not in {"mcq", "coding", "interview", "human_interview"}:
            return JsonResponse(error_response("Invalid round_type filter."), status=400)
        qs = qs.filter(round__round_type=round_type)

    search = (request.GET.get("q") or "").strip()
    if search:
        qs = qs.filter(
            Q(candidate__name__icontains=search)
            | Q(candidate__email__icontains=search)
            | Q(round__name__icontains=search)
            | Q(round__session__job_title__icontains=search)
        )

    bucket_filter = (request.GET.get("bucket") or "").strip().lower()
    if bucket_filter and bucket_filter not in VALID_BUCKETS:
        return JsonResponse(error_response(f"Invalid bucket filter '{bucket_filter}'."), status=400)

    bucket_counts = {b: 0 for b in sorted(VALID_BUCKETS)}
    matched = []
    for att in qs:
        if str(att.candidate.session_id) != str(att.round.session_id):
            continue
        b = compute_queue_bucket(att)
        bucket_counts[b] = bucket_counts.get(b, 0) + 1
        if not bucket_filter or b == bucket_filter:
            matched.append(att)

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("page_size", 25))))
    except ValueError:
        page, page_size = 1, 25

    total = len(matched)
    offset = (page - 1) * page_size
    items = [serialize_review_summary(a) for a in matched[offset : offset + page_size]]

    sessions = [
        {"id": str(s.id), "name": s.name, "job_title": s.job_title}
        for s in Session.objects.order_by("-created_at")[:100]
    ]

    return JsonResponse(
        success_response({
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "bucket_counts": bucket_counts,
            "sessions": sessions,
            "admin_role": role,
            "permissions": {
                "can_view": True,
                "can_evaluate": True,
                "can_release": role in RELEASE_ROLES,
                "can_send_email": role in RELEASE_ROLES,
            },
        })
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_detail(request, attempt_id):
    """GET /api/v1/admin/recruitment/reviews/<attempt_id> — full recruiter review detail."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        aid = validate_attempt_uuid(attempt_id, "attempt_id")
        session_id = (request.GET.get("session_id") or "").strip() or None
        if session_id:
            session_id = validate_attempt_uuid(session_id, "session_id")
    except ResultReleaseError as exc:
        return _err_resp(exc)

    qs = ApplicantRoundAttempt.objects.select_related(
        "candidate", "round", "round__session", "round__session__company"
    ).filter(candidate__deleted_at__isnull=True)
    if session_id:
        qs = qs.filter(round__session_id=session_id)
    attempt = qs.filter(id=aid).first()
    if not attempt:
        return JsonResponse(error_response("Assessment attempt not found."), status=404)
    if str(attempt.candidate.session_id) != str(attempt.round.session_id):
        return JsonResponse(error_response("Session mismatch."), status=403)

    return JsonResponse(success_response(serialize_review_detail(attempt)))


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_verify_coding(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/verify-coding"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        attempt = manual_verify_coding_attempt(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=getattr(request, "admin_role", "reviewer"),
            score=data.get("score"),
            note=data.get("note") or data.get("notes") or data.get("reason") or "",
            confirmed=data.get("confirmed") is True,
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
        )
        return JsonResponse(success_response(serialize_review_detail(attempt)))
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_mark_evaluated(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/mark-evaluated"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        attempt = mark_attempt_evaluated(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=getattr(request, "admin_role", "reviewer"),
            note=data.get("note") or data.get("reason") or "",
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
        )
        return JsonResponse(success_response(serialize_review_detail(attempt)))
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_approve_release(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/approve-release"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    if role not in RELEASE_ROLES:
        _audit_denied(request, "assessment_release_approve_denied", attempt_id)
        return JsonResponse(
            error_response("Only super_admin or hiring_manager can approve result releases."),
            status=403,
        )

    try:
        data = _parse_json(request)
        attempt, replayed = approve_result_release(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=role,
            confirmed=data.get("confirmed") is True,
            approved_feedback=data.get("approved_feedback") or "",
            include_score=bool(data.get("include_score", False)),
            reason=data.get("reason") or "",
            idempotency_key=data.get("idempotency_key") or request.headers.get("Idempotency-Key"),
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
        )
        detail = serialize_review_detail(attempt)
        detail["idempotent_replay"] = replayed
        return JsonResponse(success_response(detail))
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_reject_release(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/reject-release"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    if role not in RELEASE_ROLES:
        _audit_denied(request, "assessment_release_reject_denied", attempt_id)
        return JsonResponse(
            error_response("Only super_admin or hiring_manager can reject result releases."),
            status=403,
        )

    try:
        data = _parse_json(request)
        attempt = reject_result_release(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=role,
            reason=data.get("reason") or "",
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
        )
        return JsonResponse(success_response(serialize_review_detail(attempt)))
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_send_email(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/send-email"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    if role not in RELEASE_ROLES:
        _audit_denied(request, "assessment_release_email_denied", attempt_id)
        return JsonResponse(
            error_response("Only super_admin or hiring_manager can send candidate result emails."),
            status=403,
        )

    try:
        data = _parse_json(request)
        summary, _replayed, http_status = send_approved_result_email(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=role,
            confirmed=data.get("confirmed") is True,
            idempotency_key=data.get("idempotency_key") or request.headers.get("Idempotency-Key"),
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
            confirm_possible_duplicate=data.get("confirm_possible_duplicate") is True,
            override_reason=data.get("override_reason") or data.get("reason") or "",
        )
        if http_status == 200:
            return JsonResponse(success_response(summary), status=200)
        fallback_msg = (
            "Result email delivery outcome is unknown after timeout. Verify in Zoho before retrying."
            if http_status == 504
            else "Result email delivery failed."
        )
        return JsonResponse(
            {
                "success": False,
                "error": summary.get("error") or fallback_msg,
                "data": summary,
            },
            status=http_status,
        )
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_reconcile_email(request, attempt_id):
    """POST /api/v1/admin/recruitment/reviews/<attempt_id>/reconcile-email"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    if role not in RELEASE_ROLES:
        _audit_denied(request, "assessment_release_reconcile_email_denied", attempt_id)
        return JsonResponse(
            error_response("Only super_admin or hiring_manager can reconcile candidate result email delivery."),
            status=403,
        )

    try:
        data = _parse_json(request)
        attempt = reconcile_email_delivery(
            attempt_id=attempt_id,
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=role,
            resolution=data.get("resolution") or "",
            reason=data.get("reason") or "",
            provider_request_id=data.get("provider_request_id") or "",
            session_id=data.get("session_id") or None,
            ip_address=_client_ip(request),
        )
        return JsonResponse(success_response(serialize_review_detail(attempt)))
    except ResultReleaseError as exc:
        return _err_resp(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def review_history(request, attempt_id):
    """GET /api/v1/admin/recruitment/reviews/<attempt_id>/history"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        session_id = (request.GET.get("session_id") or "").strip() or None
        hist = get_attempt_review_history(attempt_id, session_id=session_id)
        return JsonResponse(success_response(hist))
    except ResultReleaseError as exc:
        return _err_resp(exc)
