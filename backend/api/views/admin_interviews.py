"""
Admin Human Interview Scheduling & Structured Feedback APIs (Phase 3L)
──────────────────────────────────────────────────────────────────────
RBAC:
- super_admin / hiring_manager : list, view, schedule, update, reschedule, cancel, record feedback
- reviewer                     : list, view, record feedback (403 on schedule/update/reschedule/cancel)
- support_admin                : denied (403) on all endpoints

Security invariants:
- Author identity for feedback and scheduled_by always come from verified JWT context.
- Errors are sanitized (zero stack traces leaked to clients).
- Interview actions never auto-advance, hire, or reject candidates.
"""

import json
import logging
from typing import Any, Dict, Optional

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.decorators import require_admin_role
from api.models import AdminAuditLog, AdminUser
from api.services.interview_service import (
    InterviewServiceError,
    MANAGE_ROLES,
    cancel_interview,
    get_interview_by_id,
    list_interviews,
    record_interview_feedback,
    reschedule_interview,
    schedule_interview,
    serialize_interview,
    serialize_interview_feedback,
    update_interview,
)
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)


def _client_ip(request) -> str:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


def _get_actor(request) -> Dict[str, Optional[str]]:
    email = (getattr(request, "admin_email", "") or "").strip().lower()
    role = (getattr(request, "admin_role", "") or "").strip().lower()
    name = ""
    admin_id = None
    if email:
        admin_user = (
            AdminUser.objects.filter(email__iexact=email, is_active=True)
            .only("id", "full_name", "email")
            .first()
        )
        if admin_user:
            admin_id = str(admin_user.id)
            name = admin_user.full_name or ""
    return {
        "email": email,
        "role": role,
        "name": name,
        "admin_id": admin_id,
    }


def _audit_denied(request, action: str, target_id: str = "") -> None:
    try:
        AdminAuditLog.objects.create(
            admin_email=(getattr(request, "admin_email", "") or "unknown")[:255],
            admin_role=(getattr(request, "admin_role", "") or "unknown")[:50],
            action=action[:100],
            target_type="interview",
            target_id=str(target_id)[:255],
            details={"path": request.path},
            ip_address=_client_ip(request),
        )
    except Exception:
        pass


def _parse_json_object(request) -> dict:
    try:
        data = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError, TypeError):
        raise InterviewServiceError("Invalid JSON body.", 400, "invalid_json")
    if not isinstance(data, dict):
        raise InterviewServiceError("Request body must be a JSON object.", 400, "invalid_payload")
    return data


def _interview_error_response(exc: InterviewServiceError) -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": exc.code, **(exc.details or {})},
            "error": exc.message,
        },
        status=exc.status_code,
    )


def _internal_error_response() -> JsonResponse:
    return JsonResponse(
        error_response("An internal server error occurred. Please contact support."),
        status=500,
    )


def _parse_int_query(
    raw_val: Any,
    default: int,
    *,
    min_val: int,
    max_val: int,
    field_name: str,
) -> int:
    if raw_val is None or str(raw_val).strip() == "":
        return default
    try:
        val = int(str(raw_val).strip())
    except (ValueError, TypeError):
        raise InterviewServiceError(
            f"Invalid integer for {field_name}.",
            400,
            f"invalid_{field_name}",
        )
    return max(min_val, min(max_val, val))


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def admin_interviews_root(request):
    """
    GET  /api/v1/admin/interviews — list scheduled interviews (super_admin, hiring_manager, reviewer).
    POST /api/v1/admin/interviews — schedule a human interview (super_admin, hiring_manager).
    """
    if request.method == "GET":
        try:
            page = _parse_int_query(request.GET.get("page"), 1, min_val=1, max_val=100000, field_name="page")
            page_size = _parse_int_query(
                request.GET.get("page_size"), 50, min_val=1, max_val=100, field_name="page_size"
            )
            result = list_interviews(
                candidate_id=(request.GET.get("candidate_id") or "").strip() or None,
                session_id=(request.GET.get("session_id") or "").strip() or None,
                status=(request.GET.get("status") or "").strip() or None,
                interviewer_email=(request.GET.get("interviewer_email") or "").strip() or None,
                page=page,
                page_size=page_size,
            )
            return JsonResponse(success_response(result))
        except InterviewServiceError as exc:
            return _interview_error_response(exc)
        except Exception:
            logger.exception("Unhandled error listing interviews")
            return _internal_error_response()

    if request.method == "POST":
        actor = _get_actor(request)
        if actor["role"] not in MANAGE_ROLES:
            _audit_denied(request, "schedule_interview_denied")
            return JsonResponse(
                error_response("Insufficient permissions to schedule interviews."),
                status=403,
            )
        try:
            data = _parse_json_object(request)
            idempotency_key = data.get("idempotency_key")
            if idempotency_key is None:
                idempotency_key = request.headers.get("Idempotency-Key")
            interview, replayed = schedule_interview(
                candidate_id=data.get("candidate_id"),
                session_id=data.get("session_id") or None,
                session_round_id=data.get("session_round_id") or None,
                round_label=data.get("round_label", "Human Interview"),
                scheduled_at_raw=data.get("scheduled_at"),
                duration_minutes=data.get("duration_minutes", 45),
                timezone_name=data.get("timezone_name", "Asia/Kolkata"),
                mode=data.get("mode", "video"),
                meeting_url=data.get("meeting_url", ""),
                location=data.get("location", ""),
                instructions=data.get("instructions", ""),
                interviewer_id=data.get("interviewer_id") or None,
                interviewer_email=data.get("interviewer_email", ""),
                interviewer_name=data.get("interviewer_name", ""),
                idempotency_key=idempotency_key,
                actor_email=actor["email"] or "",
                actor_role=actor["role"] or "",
                ip_address=_client_ip(request),
            )
            return JsonResponse(
                success_response({
                    "interview": serialize_interview(interview, include_feedback=True),
                    "idempotent_replay": replayed,
                }),
                status=200 if replayed else 201,
            )
        except InterviewServiceError as exc:
            return _interview_error_response(exc)
        except Exception:
            logger.exception("Unhandled error scheduling interview")
            return _internal_error_response()

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def admin_interview_detail(request, interview_id):
    """
    GET   /api/v1/admin/interviews/<interview_id> — interview detail + internal feedback.
    PATCH /api/v1/admin/interviews/<interview_id> — update details/status (super_admin, hiring_manager).
    """
    if request.method == "GET":
        try:
            interview = get_interview_by_id(interview_id)
            return JsonResponse(
                success_response({"interview": serialize_interview(interview, include_feedback=True)})
            )
        except InterviewServiceError as exc:
            return _interview_error_response(exc)
        except Exception:
            logger.exception("Unhandled error fetching interview detail")
            return _internal_error_response()

    if request.method == "PATCH":
        actor = _get_actor(request)
        if actor["role"] not in MANAGE_ROLES:
            _audit_denied(request, "update_interview_denied", str(interview_id))
            return JsonResponse(
                error_response("Insufficient permissions to update interviews."),
                status=403,
            )
        try:
            data = _parse_json_object(request)
            interview = update_interview(
                interview_id,
                status=data["status"] if "status" in data else None,
                meeting_url=data["meeting_url"] if "meeting_url" in data else None,
                location=data["location"] if "location" in data else None,
                instructions=data["instructions"] if "instructions" in data else None,
                expected_version=data.get("expected_version"),
                actor_email=actor["email"] or "",
                actor_role=actor["role"] or "",
                ip_address=_client_ip(request),
            )
            return JsonResponse(
                success_response({"interview": serialize_interview(interview, include_feedback=True)})
            )
        except InterviewServiceError as exc:
            return _interview_error_response(exc)
        except Exception:
            logger.exception("Unhandled error updating interview")
            return _internal_error_response()

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def admin_interview_reschedule(request, interview_id):
    """POST /api/v1/admin/interviews/<interview_id>/reschedule — reschedule interview preserving trail."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    actor = _get_actor(request)
    try:
        data = _parse_json_object(request)
        idempotency_key = data.get("idempotency_key")
        if idempotency_key is None:
            idempotency_key = request.headers.get("Idempotency-Key")
        interview, replayed = reschedule_interview(
            interview_id,
            scheduled_at_raw=data.get("scheduled_at"),
            duration_minutes=data["duration_minutes"] if "duration_minutes" in data else None,
            timezone_name=data["timezone_name"] if "timezone_name" in data else None,
            mode=data["mode"] if "mode" in data else None,
            meeting_url=data["meeting_url"] if "meeting_url" in data else None,
            location=data["location"] if "location" in data else None,
            instructions=data["instructions"] if "instructions" in data else None,
            reason=data.get("reason", ""),
            expected_version=data.get("expected_version"),
            idempotency_key=idempotency_key,
            actor_email=actor["email"] or "",
            actor_role=actor["role"] or "",
            ip_address=_client_ip(request),
        )
        return JsonResponse(
            success_response({
                "interview": serialize_interview(interview, include_feedback=True),
                "idempotent_replay": replayed,
            }),
            status=200 if replayed else 201,
        )
    except InterviewServiceError as exc:
        return _interview_error_response(exc)
    except Exception:
        logger.exception("Unhandled error rescheduling interview")
        return _internal_error_response()


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def admin_interview_cancel(request, interview_id):
    """POST /api/v1/admin/interviews/<interview_id>/cancel — cancel an active interview with reason."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    actor = _get_actor(request)
    try:
        data = _parse_json_object(request)
        interview, already_cancelled = cancel_interview(
            interview_id,
            reason=data.get("reason", ""),
            expected_version=data.get("expected_version"),
            actor_email=actor["email"] or "",
            actor_role=actor["role"] or "",
            ip_address=_client_ip(request),
        )
        return JsonResponse(
            success_response({
                "interview": serialize_interview(interview, include_feedback=True),
                "already_cancelled": already_cancelled,
            })
        )
    except InterviewServiceError as exc:
        return _interview_error_response(exc)
    except Exception:
        logger.exception("Unhandled error cancelling interview")
        return _internal_error_response()


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def admin_interview_feedback(request, interview_id):
    """POST /api/v1/admin/interviews/<interview_id>/feedback — upsert internal structured feedback."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    actor = _get_actor(request)
    try:
        data = _parse_json_object(request)
        feedback, created = record_interview_feedback(
            interview_id,
            recommendation=data.get("recommendation"),
            score=data.get("score"),
            strengths=data.get("strengths", ""),
            concerns=data.get("concerns", ""),
            notes=data.get("notes", ""),
            actor_email=actor["email"] or "",
            actor_role=actor["role"] or "",
            actor_name=actor["name"] or "",
            actor_admin_id=actor["admin_id"],
            ip_address=_client_ip(request),
        )
        interview = get_interview_by_id(interview_id)
        return JsonResponse(
            success_response({
                "feedback": serialize_interview_feedback(feedback),
                "interview": serialize_interview(interview, include_feedback=True),
                "created": created,
            }),
            status=201 if created else 200,
        )
    except InterviewServiceError as exc:
        return _interview_error_response(exc)
    except Exception:
        logger.exception("Unhandled error recording interview feedback")
        return _internal_error_response()
