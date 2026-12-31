"""
Admin Recruitment Pipeline APIs (Phase 2)
─────────────────────────────────────────
Unified candidate management, 7-stage recruitment pipeline, duplicate checks,
explicit manual merge, immutable stage history, recruiter assignment, and
internal recruiter notes.

RBAC:
- super_admin / admin / hiring_manager: full read + manage/transition/assign/merge/note
- reviewer: read pipeline/detail/history + append internal/interview notes
- support_admin: denied (403)
"""

import os
from datetime import datetime, timezone as dt_timezone
import json
import logging

from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.csrf import csrf_exempt

from api.decorators import require_admin_role
from api.models import AdminAuditLog, AdminUser, Candidate, Session
from api.services.candidate_pipeline_service import (
    ALLOWED_TRANSITIONS,
    ALL_STAGES,
    CORE_STAGES,
    ELIGIBLE_ASSIGNEE_ROLES,
    MANAGE_ROLES,
    OUTCOME_STAGES,
    PipelineError,
    STAGE_LABELS,
    STAGE_TO_EMAIL_TEMPLATE,
    SUPER_ROLES,
    add_candidate_note,
    assign_candidate_recruiter,
    base_candidate_queryset,
    create_pipeline_candidate,
    find_duplicates,
    merge_candidates,
    normalize_email,
    normalize_phone,
    record_hiring_decision,
    serialize_candidate_card,
    serialize_candidate_detail,
    serialize_candidate_note,
    serialize_stage_event,
    transition_candidate_stage,
    update_pipeline_candidate,
    validate_uuid,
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
            target_type="candidate",
            target_id=str(target_id)[:255],
            details={"path": request.path},
            ip_address=_client_ip(request),
        )
    except Exception:
        pass


def _pipeline_error_response(exc: PipelineError) -> JsonResponse:
    return JsonResponse(
        {
            "success": False,
            "data": {"code": exc.code, **(exc.data or {})},
            "error": exc.message,
        },
        status=exc.status_code,
    )


def _parse_json(request):
    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        raise PipelineError("Invalid JSON body.", 400, "invalid_json")
    if not isinstance(data, dict):
        raise PipelineError("Request body must be a JSON object.", 400, "invalid_payload")
    return data


def _parse_date_bound(raw: str, end_of_day: bool = False):
    if not raw:
        return None
    dt = parse_datetime(raw)
    if dt is not None:
        return dt if dt.tzinfo else dt.replace(tzinfo=dt_timezone.utc)
    d = parse_date(raw)
    if d is not None:
        if end_of_day:
            return datetime(d.year, d.month, d.day, 23, 59, 59, 999999, tzinfo=dt_timezone.utc)
        return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=dt_timezone.utc)
    return None


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_meta(request):
    """GET /api/v1/admin/recruitment/pipeline/meta — stages, transitions, sessions, assignable admins."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    role = getattr(request, "admin_role", "reviewer")
    email = getattr(request, "admin_email", "")
    can_manage = role in MANAGE_ROLES

    sessions = [
        {
            "id": str(s.id),
            "name": s.name,
            "job_title": s.job_title,
            "company_name": s.company.name if s.company else "",
            "status": s.status,
            "work_location": s.work_location or "",
            "stipend_display": s.stipend_display or "",
            "is_internal_recruitment": bool(s.is_internal_recruitment),
        }
        for s in Session.objects.select_related("company").order_by("-created_at")[:200]
    ]

    assignable = [
        {
            "id": str(u.id),
            "email": u.email,
            "full_name": u.full_name or u.email,
            "role": u.role,
        }
        for u in AdminUser.objects.filter(
            is_active=True,
            role__in=sorted(ELIGIBLE_ASSIGNEE_ROLES),
        ).order_by("full_name", "email")
    ]
    from api.apps import normalize_admin_email
    bootstrap_admin = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
    if (
        bootstrap_admin
        and email
        and normalize_email(email) == bootstrap_admin
        and role in SUPER_ROLES
        and not any(a["email"].lower() == bootstrap_admin for a in assignable)
    ):
        assignable.insert(0, {"id": None, "email": bootstrap_admin, "full_name": bootstrap_admin, "role": role})

    from api.models import Company
    companies = [
        {"id": str(c.id), "name": c.name, "email": c.email}
        for c in Company.objects.all().order_by("name")[:200]
    ]

    return JsonResponse(
        success_response({
            "admin_email": email,
            "admin_role": role,
            "permissions": {
                "can_view": True,
                "can_manage": can_manage,
                "can_transition": can_manage,
                "can_assign": can_manage,
                "can_merge": can_manage,
                "can_add_notes": True,
            },
            "core_stages": [{"id": s, "label": STAGE_LABELS[s], "email_template": STAGE_TO_EMAIL_TEMPLATE[s]} for s in CORE_STAGES],
            "outcome_stages": [{"id": s, "label": STAGE_LABELS[s], "email_template": STAGE_TO_EMAIL_TEMPLATE[s]} for s in OUTCOME_STAGES],
            "allowed_transitions": {k: sorted(v) for k, v in ALLOWED_TRANSITIONS.items()},
            "sessions": sessions,
            "companies": companies,
            "assignable_recruiters": assignable,
        })
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_candidates_root(request):
    """
    GET  /api/v1/admin/recruitment/pipeline/candidates — server-filtered, paginated list + stage_counts.
    POST /api/v1/admin/recruitment/pipeline/candidates — create candidate (super_admin/hiring_manager only).
    """
    if request.method == "GET":
        qs = base_candidate_queryset().prefetch_related("round_attempts", "seeker_application")

        session_id = (request.GET.get("session_id") or "").strip()
        if session_id:
            try:
                session_id = validate_uuid(session_id, "session_id")
            except PipelineError as exc:
                return _pipeline_error_response(exc)
            qs = qs.filter(session_id=session_id)

        job = (request.GET.get("job") or "").strip()
        if job:
            qs = qs.filter(Q(session__job_title__icontains=job) | Q(session__name__icontains=job))

        assigned = normalize_email(request.GET.get("assigned_recruiter") or "")
        if assigned:
            qs = qs.filter(
                Q(assigned_recruiter_email__iexact=assigned)
                | Q(assigned_recruiter__email__iexact=assigned)
            )

        source = (request.GET.get("source") or "").strip()
        if source:
            qs = qs.filter(source=source)

        date_from = _parse_date_bound((request.GET.get("date_from") or "").strip(), end_of_day=False)
        if date_from:
            qs = qs.filter(Q(applied_at__gte=date_from) | Q(applied_at__isnull=True, created_at__gte=date_from))

        date_to = _parse_date_bound((request.GET.get("date_to") or "").strip(), end_of_day=True)
        if date_to:
            qs = qs.filter(Q(applied_at__lte=date_to) | Q(applied_at__isnull=True, created_at__lte=date_to))

        search = (request.GET.get("q") or "").strip()
        if search:
            norm_digits = normalize_phone(search)
            search_q = (
                Q(name__icontains=search)
                | Q(email__icontains=search)
                | Q(normalized_email__icontains=normalize_email(search))
                | Q(phone__icontains=search)
            )
            if norm_digits and len(norm_digits) >= 4:
                search_q |= Q(normalized_phone__icontains=norm_digits)
            qs = qs.filter(search_q)

        # Compute per-stage counts BEFORE applying single-stage filter so Kanban headers stay accurate.
        stage_counts = {s: 0 for s in ALL_STAGES}
        for row in qs.values("pipeline_stage").annotate(c=Count("id")):
            if row["pipeline_stage"] in stage_counts:
                stage_counts[row["pipeline_stage"]] = row["c"]

        stage_param = (request.GET.get("stage") or "").strip().lower()
        stages_param = (request.GET.get("stages") or "").strip().lower()
        if stage_param:
            if stage_param not in ALL_STAGES:
                return _pipeline_error_response(
                    PipelineError(f"Invalid stage filter '{stage_param}'.", 400, "invalid_stage")
                )
            qs = qs.filter(pipeline_stage=stage_param)
        elif stages_param:
            raw_wanted = [s.strip() for s in stages_param.split(",") if s.strip()]
            invalid_wanted = [s for s in raw_wanted if s not in ALL_STAGES]
            if invalid_wanted:
                return _pipeline_error_response(
                    PipelineError(f"Invalid stage filter value(s): {', '.join(invalid_wanted)}", 400, "invalid_stage")
                )
            if raw_wanted:
                qs = qs.filter(pipeline_stage__in=raw_wanted)

        sort_by = (request.GET.get("sort_by") or "applied_at").strip()
        sort_order = (request.GET.get("sort_order") or "desc").strip().lower()
        allowed_sorts = {
            "applied_at": "applied_at",
            "created_at": "created_at",
            "updated_at": "updated_at",
            "name": "name",
            "match_score": "match_score",
            "pipeline_stage": "pipeline_stage",
        }
        order_field = allowed_sorts.get(sort_by, "created_at")
        if sort_order == "asc":
            qs = qs.order_by(F(order_field).asc(nulls_last=True), "created_at")
        else:
            qs = qs.order_by(F(order_field).desc(nulls_last=True), "-created_at")

        try:
            page = max(1, int(request.GET.get("page", 1)))
            page_size = min(100, max(1, int(request.GET.get("page_size", 50))))
        except ValueError:
            page, page_size = 1, 50

        total = qs.count()
        offset = (page - 1) * page_size
        items = [serialize_candidate_card(c) for c in qs[offset : offset + page_size]]

        return JsonResponse(
            success_response({
                "items": items,
                "total": total,
                "page": page,
                "page_size": page_size,
                "pages": (total + page_size - 1) // page_size if page_size > 0 else 0,
                "stage_counts": stage_counts,
            })
        )

    if request.method == "POST":
        role = getattr(request, "admin_role", "reviewer")
        if role not in MANAGE_ROLES:
            _audit_denied(request, "pipeline_create_denied")
            return JsonResponse(
                error_response("Insufficient permissions to create candidates."),
                status=403,
            )
        try:
            data = _parse_json(request)
            candidate, warnings = create_pipeline_candidate(
                data=data,
                actor_email=getattr(request, "admin_email", "admin@between.com"),
                actor_role=role,
                ip_address=_client_ip(request),
            )
            hydrated = base_candidate_queryset().prefetch_related(
                "round_attempts__round",
                "stage_events",
                "pipeline_notes",
                "seeker_application",
            ).get(id=candidate.id)
            return JsonResponse(
                success_response({
                    "candidate": serialize_candidate_detail(hydrated),
                    "warnings": warnings,
                }),
                status=201,
            )
        except PipelineError as exc:
            return _pipeline_error_response(exc)

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_check_duplicates(request):
    """POST /api/v1/admin/recruitment/pipeline/candidates/check-duplicates"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        result = find_duplicates(
            session_id=str(data.get("session_id") or "").strip() or None,
            email=str(data.get("email") or ""),
            phone=str(data.get("phone") or ""),
            exclude_candidate_id=str(data.get("exclude_candidate_id") or "").strip() or None,
        )
        return JsonResponse(success_response(result))
    except PipelineError as exc:
        return _pipeline_error_response(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def pipeline_merge_candidates(request):
    """POST /api/v1/admin/recruitment/pipeline/candidates/merge"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        target, summary = merge_candidates(
            source_candidate_id=str(data.get("source_candidate_id") or "").strip(),
            target_candidate_id=str(data.get("target_candidate_id") or "").strip(),
            session_id=str(data.get("session_id") or "").strip(),
            reason=str(data.get("reason") or ""),
            actor_email=getattr(request, "admin_email", "admin@between.com"),
            actor_role=getattr(request, "admin_role", "hiring_manager"),
            ip_address=_client_ip(request),
        )
        return JsonResponse(success_response({"target_candidate_id": str(target.id), "merge_summary": summary}))
    except PipelineError as exc:
        return _pipeline_error_response(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_candidate_detail(request, cand_id):
    """
    GET   /api/v1/admin/recruitment/pipeline/candidates/<cand_id> — unified candidate detail.
    PATCH /api/v1/admin/recruitment/pipeline/candidates/<cand_id> — update profile/accommodations.
    """
    try:
        cand_id = validate_uuid(cand_id, "candidate_id")
        session_id = (request.GET.get("session_id") or "").strip() or None
        if session_id:
            session_id = validate_uuid(session_id, "session_id")
    except PipelineError as exc:
        return _pipeline_error_response(exc)

    if request.method == "GET":
        qs = base_candidate_queryset().prefetch_related(
            "round_attempts__round",
            "stage_events",
            "pipeline_notes",
            "seeker_application",
        )
        if session_id:
            qs = qs.filter(session_id=session_id)
        candidate = qs.filter(id=cand_id).first()
        if not candidate:
            return JsonResponse(error_response("Candidate not found"), status=404)
        return JsonResponse(success_response(serialize_candidate_detail(candidate, include_internal_notes=True)))

    if request.method == "PATCH":
        role = getattr(request, "admin_role", "reviewer")
        if role not in MANAGE_ROLES:
            _audit_denied(request, "pipeline_update_denied", cand_id)
            return JsonResponse(
                error_response("Insufficient permissions to update candidate details."),
                status=403,
            )
        try:
            data = _parse_json(request)
            req_session_id = str(data.get("session_id") or session_id or "").strip() or None
            candidate, warnings = update_pipeline_candidate(
                candidate_id=cand_id,
                data=data,
                actor_email=getattr(request, "admin_email", "admin@between.com"),
                actor_role=role,
                session_id=req_session_id,
                ip_address=_client_ip(request),
            )
            hydrated = base_candidate_queryset().prefetch_related(
                "round_attempts__round",
                "stage_events",
                "pipeline_notes",
                "seeker_application",
            ).get(id=candidate.id)
            return JsonResponse(
                success_response({
                    "candidate": serialize_candidate_detail(hydrated),
                    "warnings": warnings,
                })
            )
        except PipelineError as exc:
            return _pipeline_error_response(exc)

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def pipeline_candidate_transition(request, cand_id):
    """POST /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/transition"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        candidate, event, replayed = transition_candidate_stage(
            candidate_id=cand_id,
            to_stage=data.get("to_stage"),
            actor_email=getattr(request, "admin_email", "admin@between.com"),
            actor_role=getattr(request, "admin_role", "hiring_manager"),
            reason=data.get("reason", ""),
            notes=data.get("notes", ""),
            manual_override=bool(data.get("manual_override", False)),
            expected_version=data.get("expected_version"),
            idempotency_key=data.get("idempotency_key"),
            session_id=str(data.get("session_id") or "").strip() or None,
            ip_address=_client_ip(request),
        )
        hydrated = base_candidate_queryset().prefetch_related(
            "round_attempts__round",
            "stage_events",
            "pipeline_notes",
            "seeker_application",
        ).get(id=candidate.id)
        return JsonResponse(
            success_response({
                "candidate": serialize_candidate_detail(hydrated),
                "event": serialize_stage_event(event),
                "idempotent_replay": replayed,
            })
        )
    except PipelineError as exc:
        return _pipeline_error_response(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def pipeline_candidate_decision(request, cand_id):
    """POST /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/decision"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        candidate, event, replayed = record_hiring_decision(
            cand_id,
            decision_stage=data.get("decision_stage") or data.get("to_stage") or "",
            reason=data.get("reason", ""),
            notes=data.get("notes", ""),
            expected_version=data.get("expected_version"),
            idempotency_key=data.get("idempotency_key"),
            manual_override=bool(data.get("manual_override", False)),
            offer_details=data.get("offer_details"),
            session_id=str(data.get("session_id") or "").strip() or None,
            actor_email=getattr(request, "admin_email", "admin@between.com"),
            actor_role=getattr(request, "admin_role", "hiring_manager"),
            ip_address=_client_ip(request),
        )
        hydrated = base_candidate_queryset().prefetch_related(
            "round_attempts__round",
            "stage_events",
            "pipeline_notes",
            "seeker_application",
        ).get(id=candidate.id)
        return JsonResponse(
            success_response({
                "candidate": serialize_candidate_detail(hydrated),
                "event": serialize_stage_event(event),
                "idempotent_replay": replayed,
            })
        )
    except PipelineError as exc:
        return _pipeline_error_response(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_candidate_history(request, cand_id):
    """GET /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/history"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        cand_id = validate_uuid(cand_id, "candidate_id")
        session_id = (request.GET.get("session_id") or "").strip() or None
        if session_id:
            session_id = validate_uuid(session_id, "session_id")
    except PipelineError as exc:
        return _pipeline_error_response(exc)
    qs = Candidate.objects.filter(id=cand_id, deleted_at__isnull=True)
    if session_id:
        qs = qs.filter(session_id=session_id)
    candidate = qs.first()
    if not candidate:
        return JsonResponse(error_response("Candidate not found"), status=404)

    events_qs = candidate.stage_events.all().order_by("-created_at")
    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("page_size", 50))))
    except ValueError:
        page, page_size = 1, 50

    total = events_qs.count()
    offset = (page - 1) * page_size
    items = [serialize_stage_event(e) for e in events_qs[offset : offset + page_size]]
    return JsonResponse(
        success_response({
            "candidate_id": str(candidate.id),
            "current_stage": candidate.pipeline_stage,
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        })
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def pipeline_candidate_assign(request, cand_id):
    """POST /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/assign"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data = _parse_json(request)
        candidate = assign_candidate_recruiter(
            candidate_id=cand_id,
            actor_email=getattr(request, "admin_email", "admin@between.com"),
            actor_role=getattr(request, "admin_role", "hiring_manager"),
            recruiter_email=str(data.get("assigned_recruiter_email") or ""),
            recruiter_id=str(data.get("assigned_recruiter_id") or "").strip() or None,
            session_id=str(data.get("session_id") or "").strip() or None,
            ip_address=_client_ip(request),
        )
        return JsonResponse(
            success_response({
                "candidate_id": str(candidate.id),
                "assigned_recruiter_email": candidate.assigned_recruiter_email,
                "assigned_recruiter_id": str(candidate.assigned_recruiter_id) if candidate.assigned_recruiter_id else None,
                "version": candidate.version,
            })
        )
    except PipelineError as exc:
        return _pipeline_error_response(exc)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def pipeline_candidate_notes(request, cand_id):
    """
    GET  /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/notes — list internal notes.
    POST /api/v1/admin/recruitment/pipeline/candidates/<cand_id>/notes — append internal note.
    """
    try:
        cand_id = validate_uuid(cand_id, "candidate_id")
        session_id = (request.GET.get("session_id") or "").strip() or None
        if session_id:
            session_id = validate_uuid(session_id, "session_id")
    except PipelineError as exc:
        return _pipeline_error_response(exc)

    if request.method == "GET":
        qs = Candidate.objects.filter(id=cand_id, deleted_at__isnull=True)
        if session_id:
            qs = qs.filter(session_id=session_id)
        candidate = qs.first()
        if not candidate:
            return JsonResponse(error_response("Candidate not found"), status=404)
        notes = [serialize_candidate_note(n) for n in candidate.pipeline_notes.all().order_by("-created_at")[:100]]
        return JsonResponse(success_response({"candidate_id": str(candidate.id), "items": notes}))

    if request.method == "POST":
        try:
            data = _parse_json(request)
            note = add_candidate_note(
                candidate_id=cand_id,
                body=data.get("body", ""),
                note_type=data.get("note_type", "internal"),
                actor_email=getattr(request, "admin_email", "admin@between.com"),
                actor_role=getattr(request, "admin_role", "reviewer"),
                session_id=str(data.get("session_id") or session_id or "").strip() or None,
                ip_address=_client_ip(request),
            )
            return JsonResponse(success_response(serialize_candidate_note(note)), status=201)
        except PipelineError as exc:
            return _pipeline_error_response(exc)

    return JsonResponse(error_response("Method not allowed"), status=405)
