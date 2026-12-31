"""
Admin Mail Studio APIs (Phase 1 / Phase 3L)
───────────────────────────────────────────
Editable recruitment email templates (8 types), HTML preview, test-send,
confirmed bulk send with deduplication/validation/rate-limiting/FK checks/
idempotency/unknown-delivery blocking, reconciliation endpoint, email send
history, and honest Cloudflare R2 storage readiness status.
"""

import json
import logging
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.decorators import redis_client, require_admin_role
from api.models import (
    EmailTemplate,
    RecruitmentEmailLog,
    RecruitmentEmailTemplateType,
)
from api.services.recruitment_email_service import (
    ALLOWED_TEMPLATE_VARIABLES,
    DEFAULT_TEMPLATE_MAP,
    RecruitmentEmailError,
    dispatch_recruitment_emails,
    ensure_default_templates,
    get_delivery_mode,
    is_safe_url,
    parse_and_validate_recipients,
    reconcile_recruitment_email_log,
    render_recruitment_email,
    sanitize_template_html,
    serialize_email_log,
    serialize_template,
)
from api.services.storage_status import calculate_recording_quota, get_r2_storage_status
from api.views.admin_views import log_admin_action
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_VALID_TYPES = {c[0] for c in RecruitmentEmailTemplateType.choices}
_VALID_HISTORY_STATUSES = {"queued", "sent", "failed", "unknown", "test"}


def _client_ip(request) -> str:
    return (
        request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
        or request.META.get("REMOTE_ADDR", "")
    )


def _parse_json_dict(request):
    try:
        data = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None


def _check_admin_mail_rate_limit(admin_email: str, bucket: str, limit: int, window_seconds: int):
    """Redis rate limit returning (state, retry_after) where state in {'ok', 'limited', 'unavailable'}.

    Fails closed when Redis is unavailable so bulk/test email sending cannot bypass throttling.
    """
    key = f"rl:admin_mail:{bucket}:{admin_email}"
    if redis_client is None:
        logger.error("Admin mail rate limit unavailable (%s): redis_client is None", bucket)
        return "unavailable", window_seconds
    try:
        current = redis_client.incr(key)
    except Exception as exc:
        logger.error("Admin mail rate limit unavailable (%s): %s", bucket, type(exc).__name__)
        return "unavailable", window_seconds
    if current == 1:
        try:
            redis_client.expire(key, window_seconds)
        except Exception as exc:
            logger.error("Admin mail rate limit unavailable (%s): %s", bucket, type(exc).__name__)
            try:
                redis_client.delete(key)
            except Exception as cleanup_exc:
                logger.warning("Admin mail rate limit cleanup failed (%s): %s", bucket, type(cleanup_exc).__name__)
            return "unavailable", window_seconds
    if current > limit:
        try:
            raw_ttl = redis_client.ttl(key)
            retry_after = max(1, int(raw_ttl)) if not isinstance(raw_ttl, bool) and int(raw_ttl) > 0 else window_seconds
        except Exception:
            retry_after = window_seconds
        return "limited", retry_after
    return "ok", 0


def _resolve_template_payload(data: dict) -> dict:
    """Resolve template fields from request overrides or saved EmailTemplate / defaults."""
    slug = (data.get("template_slug") or data.get("slug") or "aptitude").strip().lower()
    tpl = EmailTemplate.objects.filter(slug=slug).first()
    fallback = DEFAULT_TEMPLATE_MAP.get(slug) or DEFAULT_TEMPLATE_MAP["custom"]

    if tpl:
        base = serialize_template(tpl)
    else:
        base = {
            "slug": fallback["slug"],
            "name": fallback["name"],
            "template_type": fallback["template_type"],
            "subject_template": fallback["subject_template"],
            "body_html_template": fallback["body_html_template"],
            "body_text_template": fallback["body_text_template"],
            "default_values": fallback["default_values"],
        }

    return {
        "slug": base["slug"],
        "name": base["name"],
        "template_type": data.get("template_type") or base["template_type"],
        "subject_template": (
            data["subject_template"] if data.get("subject_template") is not None else base["subject_template"]
        ),
        "body_html_template": (
            data["body_html_template"] if data.get("body_html_template") is not None else base["body_html_template"]
        ),
        "body_text_template": (
            data["body_text_template"] if data.get("body_text_template") is not None else base["body_text_template"]
        ),
        "default_values": base.get("default_values") or {},
    }


def _merge_variables(defaults: dict, provided: dict) -> dict:
    merged = dict(defaults or {})
    if isinstance(provided, dict):
        for k, v in provided.items():
            if v is not None:
                merged[k] = v
    return merged


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_templates_root(request):
    """
    GET  /api/v1/admin/recruitment/templates — list all recruitment email templates.
    POST /api/v1/admin/recruitment/templates — create a custom template.
    """
    if request.method == "GET":
        ensure_default_templates()
        templates = EmailTemplate.objects.all().order_by("is_system_default", "name")
        order = {
            "aptitude": 1,
            "coding": 2,
            "ai_interview": 3,
            "human_interview": 4,
            "shortlisting": 5,
            "offer": 6,
            "rejection": 7,
            "custom": 8,
        }
        serialized = sorted(
            [serialize_template(t) for t in templates],
            key=lambda x: (order.get(x["slug"], 99), x["name"]),
        )
        return JsonResponse(
            success_response({
                "templates": serialized,
                "available_variables": ALLOWED_TEMPLATE_VARIABLES,
            })
        )

    if request.method == "POST":
        data, err_resp = _parse_json_dict(request)
        if err_resp is not None:
            return err_resp

        slug = (data.get("slug") or "").strip().lower()
        name = (data.get("name") or "").strip()
        template_type = (data.get("template_type") or "custom").strip().lower()
        subject_template = (data.get("subject_template") or "").strip()
        body_html_template = sanitize_template_html(data.get("body_html_template") or "")
        body_text_template = (data.get("body_text_template") or "").strip()

        if not _SLUG_RE.match(slug):
            return JsonResponse(
                error_response("Slug must be 2-63 lowercase letters, digits, hyphens, or underscores."),
                status=400,
            )
        if not name or not subject_template or not body_html_template.strip():
            return JsonResponse(
                error_response("name, subject_template, and body_html_template are required."),
                status=400,
            )
        if template_type not in _VALID_TYPES:
            return JsonResponse(error_response("Invalid template_type."), status=400)
        if EmailTemplate.objects.filter(slug=slug).exists():
            return JsonResponse(error_response(f"Template slug '{slug}' already exists."), status=409)

        tpl = EmailTemplate.objects.create(
            slug=slug,
            name=name[:120],
            template_type=template_type,
            subject_template=subject_template[:255],
            body_html_template=body_html_template,
            body_text_template=body_text_template,
            available_variables=ALLOWED_TEMPLATE_VARIABLES,
            default_values=data.get("default_values") if isinstance(data.get("default_values"), dict) else {},
            is_system_default=False,
            is_active=True,
            updated_by=getattr(request, "admin_email", "admin"),
        )
        log_admin_action(
            request,
            "create_email_template",
            target_type="email_template",
            target_id=tpl.slug,
            details={"template_type": tpl.template_type},
        )
        return JsonResponse(success_response(serialize_template(tpl)), status=201)

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_template_detail(request, slug):
    """PATCH /api/v1/admin/recruitment/templates/<slug> — edit a template."""
    if request.method != "PATCH":
        return JsonResponse(error_response("Method not allowed"), status=405)

    ensure_default_templates()
    tpl = EmailTemplate.objects.filter(slug=slug.strip().lower()).first()
    if not tpl:
        return JsonResponse(error_response("Template not found"), status=404)

    data, err_resp = _parse_json_dict(request)
    if err_resp is not None:
        return err_resp

    if "name" in data and str(data["name"]).strip():
        tpl.name = str(data["name"]).strip()[:120]
    if "subject_template" in data and str(data["subject_template"]).strip():
        tpl.subject_template = str(data["subject_template"]).strip()[:255]
    if "body_html_template" in data:
        cleaned_html = sanitize_template_html(str(data["body_html_template"] or ""))
        if not cleaned_html.strip():
            return JsonResponse(error_response("body_html_template cannot be empty."), status=400)
        tpl.body_html_template = cleaned_html
    if "body_text_template" in data:
        tpl.body_text_template = str(data["body_text_template"] or "")
    if "default_values" in data and isinstance(data["default_values"], dict):
        tpl.default_values = data["default_values"]
    if "is_active" in data:
        tpl.is_active = bool(data["is_active"])

    tpl.updated_by = getattr(request, "admin_email", "admin")
    tpl.save()

    log_admin_action(
        request,
        "update_email_template",
        target_type="email_template",
        target_id=tpl.slug,
        details={"updated_fields": sorted(list(data.keys()))},
    )
    return JsonResponse(success_response(serialize_template(tpl)))


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_template_reset(request, slug):
    """POST /api/v1/admin/recruitment/templates/<slug>/reset — restore system default."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    norm_slug = slug.strip().lower()
    default_def = DEFAULT_TEMPLATE_MAP.get(norm_slug)
    if not default_def:
        return JsonResponse(error_response("No system default exists for this template slug."), status=404)

    tpl, _ = EmailTemplate.objects.update_or_create(
        slug=norm_slug,
        defaults={
            "name": default_def["name"],
            "template_type": default_def["template_type"],
            "subject_template": default_def["subject_template"],
            "body_html_template": default_def["body_html_template"],
            "body_text_template": default_def["body_text_template"],
            "available_variables": default_def["available_variables"],
            "default_values": default_def["default_values"],
            "is_system_default": True,
            "is_active": True,
            "updated_by": getattr(request, "admin_email", "admin"),
        },
    )
    log_admin_action(
        request,
        "reset_email_template",
        target_type="email_template",
        target_id=norm_slug,
    )
    return JsonResponse(success_response(serialize_template(tpl)))


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_mail_preview(request):
    """POST /api/v1/admin/recruitment/mail/preview — render safe HTML/text preview."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    data, err_resp = _parse_json_dict(request)
    if err_resp is not None:
        return err_resp

    resolved = _resolve_template_payload(data)
    variables = _merge_variables(resolved["default_values"], data.get("variables") or {})
    variables.setdefault("candidate_name", data.get("preview_name") or "Candidate Name")

    cta_url = (data.get("cta_url") or variables.get("action_url") or variables.get("meeting_url") or "").strip()
    if cta_url and not is_safe_url(cta_url):
        return JsonResponse(error_response("CTA URL must start with http:// or https://"), status=400)

    try:
        rendered = render_recruitment_email(
            subject_template=resolved["subject_template"],
            body_html_template=resolved["body_html_template"],
            body_text_template=resolved["body_text_template"],
            variables=variables,
            badge_text=resolved["name"],
            cta_label=data.get("cta_label") or variables.get("action_label"),
            cta_url=cta_url or None,
            is_test=bool(data.get("is_test", False)),
        )
    except ValueError as exc:
        return JsonResponse(error_response(str(exc)), status=400)

    return JsonResponse(success_response(rendered))


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_mail_send_test(request):
    """
    POST /api/v1/admin/recruitment/mail/send-test
    Sends a single [TEST] email (no Candidate/Attempt rows created) and reports delivery_mode.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    admin_email = getattr(request, "admin_email", None) or "unknown"
    rl_state, retry_after = _check_admin_mail_rate_limit(admin_email, "test_send", limit=10, window_seconds=300)
    if rl_state == "unavailable":
        return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
    if rl_state == "limited":
        return JsonResponse(
            {
                "success": False,
                "error": f"Test email rate limit reached. Try again in {retry_after}s.",
                "data": {"retry_after_seconds": retry_after},
            },
            status=429,
        )

    data, err_resp = _parse_json_dict(request)
    if err_resp is not None:
        return err_resp

    target_email = (data.get("test_email") or admin_email or "").strip().lower()
    try:
        validate_email(target_email)
    except ValidationError:
        return JsonResponse(error_response("A valid test_email address is required."), status=400)

    resolved = _resolve_template_payload(data)
    variables = _merge_variables(resolved["default_values"], data.get("variables") or {})
    cta_url = (data.get("cta_url") or variables.get("action_url") or variables.get("meeting_url") or "").strip()
    if cta_url and not is_safe_url(cta_url):
        return JsonResponse(error_response("CTA URL must start with http:// or https://"), status=400)

    try:
        dispatch = dispatch_recruitment_emails(
            recipients=[{"name": (data.get("test_name") or "Admin Test").strip()[:120], "email": target_email}],
            template_type=resolved["template_type"] if resolved["template_type"] in _VALID_TYPES else "custom",
            template_slug=resolved["slug"],
            subject_template=resolved["subject_template"],
            body_html_template=resolved["body_html_template"],
            body_text_template=resolved["body_text_template"],
            base_variables=variables,
            badge_text=resolved["name"],
            cta_label=data.get("cta_label") or variables.get("action_label"),
            cta_url=cta_url or None,
            sent_by=admin_email,
            is_test_send=True,
            candidate_id=data.get("candidate_id"),
            session_id=data.get("session_id"),
            round_id=data.get("round_id"),
            attempt_id=data.get("attempt_id"),
            allow_missing_action_url=(data.get("allow_missing_action_url") is True),
        )
    except RecruitmentEmailError as exc:
        return JsonResponse({"success": False, "error": exc.message, "data": {"code": exc.code}}, status=exc.status_code)

    log_admin_action(
        request,
        "send_test_recruitment_mail",
        target_type="email_template",
        target_id=resolved["slug"],
        details={
            "sent_count": dispatch["sent_count"],
            "failed_count": dispatch["failed_count"],
            "unknown_count": dispatch["unknown_count"],
            "delivery_mode": dispatch["delivery_mode"],
            "provider": dispatch["provider"],
        },
    )

    if dispatch["sent_count"] > 0:
        return JsonResponse(success_response(dispatch), status=200)
    err_msg = (
        "Test email delivery outcome is unknown. Check History before retrying."
        if dispatch["unknown_count"] > 0
        else "Test email failed to dispatch."
    )
    return JsonResponse({"success": False, "error": err_msg, "data": dispatch}, status=502)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_mail_send(request):
    """
    POST /api/v1/admin/recruitment/mail/send
    Single or bulk dispatch with:
    - explicit confirmed=True gate
    - email format validation & duplicate-recipient prevention
    - batch size cap (RECRUITMENT_BULK_MAX_RECIPIENTS, default 50)
    - per-admin rate limit (5 batches / 5 min)
    - validated optional FK linking (candidate_id, session_id, round_id, attempt_id)
    - idempotency_key dedup & unknown-delivery retry blocking
    - per-recipient structured reporting (sent, failed, unknown, blocked)
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    data, err_resp = _parse_json_dict(request)
    if err_resp is not None:
        return err_resp

    if data.get("confirmed") is not True:
        return JsonResponse(
            error_response("Explicit confirmation is required before sending recruitment emails."),
            status=400,
        )

    admin_email = getattr(request, "admin_email", None) or "unknown"
    rl_state, retry_after = _check_admin_mail_rate_limit(admin_email, "bulk_send", limit=5, window_seconds=300)
    if rl_state == "unavailable":
        return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
    if rl_state == "limited":
        return JsonResponse(
            {
                "success": False,
                "error": f"Send rate limit reached. Please wait {retry_after}s before sending another batch.",
                "data": {"retry_after_seconds": retry_after},
            },
            status=429,
        )

    max_recipients = int(getattr(settings, "RECRUITMENT_BULK_MAX_RECIPIENTS", 50))
    raw_items = data.get("items")
    allow_missing_action_url = data.get("allow_missing_action_url") is True

    if raw_items is not None:
        if not isinstance(raw_items, list) or len(raw_items) == 0:
            return JsonResponse(
                error_response("items must be a non-empty list of per-recipient payloads."),
                status=400,
            )
        if len(raw_items) > max_recipients:
            return JsonResponse(
                error_response(f"Maximum {max_recipients} unique recipients allowed per batch (got {len(raw_items)})."),
                status=400,
            )
        parsed = {
            "total_input": len(raw_items),
            "valid": raw_items,
            "skipped_duplicates": [],
            "invalid": [],
        }
    else:
        parsed = parse_and_validate_recipients(data.get("recipients"))
        valid_recipients = parsed["valid"]
        if not valid_recipients:
            return JsonResponse(
                {
                    "success": False,
                    "error": "No valid recipients provided.",
                    "data": {
                        "total_input": parsed["total_input"],
                        "invalid_recipients": parsed["invalid"],
                        "skipped_duplicates": parsed["skipped_duplicates"],
                    },
                },
                status=400,
            )

        if len(valid_recipients) > max_recipients:
            return JsonResponse(
                error_response(f"Maximum {max_recipients} unique recipients allowed per batch (got {len(valid_recipients)})."),
                status=400,
            )

    resolved = _resolve_template_payload(data)
    variables = _merge_variables(resolved["default_values"], data.get("variables") or {})
    cta_url = (data.get("cta_url") or variables.get("action_url") or variables.get("meeting_url") or "").strip()
    if cta_url and not is_safe_url(cta_url):
        return JsonResponse(error_response("CTA URL must start with http:// or https://"), status=400)

    try:
        dispatch = dispatch_recruitment_emails(
            recipients=[] if raw_items is not None else parsed["valid"],
            template_type=resolved["template_type"] if resolved["template_type"] in _VALID_TYPES else "custom",
            template_slug=resolved["slug"],
            subject_template=resolved["subject_template"],
            body_html_template=resolved["body_html_template"],
            body_text_template=resolved["body_text_template"],
            base_variables=variables,
            badge_text=resolved["name"],
            cta_label=data.get("cta_label") or variables.get("action_label"),
            cta_url=cta_url or None,
            sent_by=admin_email,
            is_test_send=False,
            candidate_id=data.get("candidate_id"),
            session_id=data.get("session_id"),
            round_id=data.get("round_id"),
            attempt_id=data.get("attempt_id"),
            idempotency_key=data.get("idempotency_key"),
            items=raw_items,
            allow_missing_action_url=allow_missing_action_url,
        )
    except RecruitmentEmailError as exc:
        return JsonResponse({"success": False, "error": exc.message, "data": {"code": exc.code}}, status=exc.status_code)

    summary = {
        "total_input": parsed["total_input"],
        "unique_count": len(parsed["valid"]),
        "sent_count": dispatch["sent_count"],
        "failed_count": dispatch["failed_count"],
        "unknown_count": dispatch["unknown_count"],
        "blocked_count": dispatch["blocked_count"],
        "replayed_count": dispatch["replayed_count"],
        "skipped_duplicates": parsed["skipped_duplicates"],
        "invalid_recipients": parsed["invalid"],
        "provider": dispatch["provider"],
        "delivery_mode": dispatch["delivery_mode"],
        "results": dispatch["results"],
        "partial_failure": (
            dispatch["sent_count"] > 0
            and (
                dispatch["failed_count"] > 0
                or dispatch["unknown_count"] > 0
                or dispatch["blocked_count"] > 0
            )
        ),
    }

    log_admin_action(
        request,
        "send_recruitment_mail_batch",
        target_type="email_template",
        target_id=resolved["slug"],
        details={
            "unique_count": summary["unique_count"],
            "sent_count": summary["sent_count"],
            "failed_count": summary["failed_count"],
            "unknown_count": summary["unknown_count"],
            "blocked_count": summary["blocked_count"],
            "replayed_count": summary["replayed_count"],
            "skipped_duplicates_count": len(summary["skipped_duplicates"]),
            "invalid_count": len(summary["invalid_recipients"]),
            "provider": summary["provider"],
            "delivery_mode": summary["delivery_mode"],
        },
    )

    if dispatch["sent_count"] > 0:
        return JsonResponse(success_response(summary), status=200)
    if dispatch["blocked_count"] > 0 and dispatch["failed_count"] == 0 and dispatch["unknown_count"] == 0:
        return JsonResponse(
            {
                "success": False,
                "error": "Recipient send blocked pending reconciliation of an unknown delivery.",
                "data": summary,
            },
            status=409,
        )
    if dispatch["unknown_count"] > 0:
        return JsonResponse(
            {
                "success": False,
                "error": "Delivery status is unknown for one or more recipients. Reconcile in History before retrying.",
                "data": summary,
            },
            status=502,
        )
    return JsonResponse(
        {
            "success": False,
            "error": "All recipient email sends failed.",
            "data": summary,
        },
        status=502,
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_mail_reconcile(request, log_id):
    """
    POST /api/v1/admin/recruitment/mail/history/<log_id>/reconcile
    Explicitly reconcile a RecruitmentEmailLog entry in 'unknown' status.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    data, err_resp = _parse_json_dict(request)
    if err_resp is not None:
        return err_resp

    try:
        updated = reconcile_recruitment_email_log(
            log_id=log_id,
            resolution=data.get("resolution") or "",
            reason=data.get("reason") or "",
            actor_email=getattr(request, "admin_email", "unknown"),
            actor_role=getattr(request, "admin_role", "hiring_manager"),
            ip_address=_client_ip(request),
        )
    except RecruitmentEmailError as exc:
        return JsonResponse(error_response(exc.message), status=exc.status_code)

    return JsonResponse(success_response(updated), status=200)


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager")
def recruitment_mail_history(request):
    """GET /api/v1/admin/recruitment/mail/history — paginated outbound history."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    qs = RecruitmentEmailLog.objects.all().order_by("-created_at")

    template_type = (request.GET.get("template_type") or "").strip().lower()
    if template_type and template_type in _VALID_TYPES:
        qs = qs.filter(template_type=template_type)

    status_filter = (request.GET.get("status") or "").strip().lower()
    if status_filter in _VALID_HISTORY_STATUSES:
        qs = qs.filter(status=status_filter)

    include_tests = (request.GET.get("include_tests") or "true").strip().lower()
    if include_tests in {"false", "0", "no"}:
        qs = qs.filter(is_test_send=False)

    import uuid as _uuid
    for param_name in ("candidate_id", "session_id", "round_id", "attempt_id"):
        raw_uuid = (request.GET.get(param_name) or "").strip()
        if raw_uuid:
            try:
                norm_uuid = str(_uuid.UUID(raw_uuid))
            except ValueError:
                return JsonResponse(error_response(f"Invalid {param_name} UUID."), status=400)
            qs = qs.filter(**{param_name: norm_uuid})

    recipient_email = (request.GET.get("recipient_email") or "").strip().lower()
    if recipient_email:
        qs = qs.filter(recipient_email__iexact=recipient_email)

    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(recipient_email__icontains=q)
            | Q(recipient_name__icontains=q)
            | Q(subject__icontains=q)
            | Q(sent_by__icontains=q)
        )

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("page_size", 25))))
    except ValueError:
        page, page_size = 1, 25

    total = qs.count()
    offset = (page - 1) * page_size
    rows = qs[offset : offset + page_size]

    items = [serialize_email_log(row) for row in rows]

    return JsonResponse(
        success_response({
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        })
    )


@csrf_exempt
@require_admin_role("super_admin", "hiring_manager", "reviewer")
def recruitment_storage_status(request):
    """
    GET /api/v1/admin/recruitment/storage-status
    Reports honest R2 readiness status + email delivery mode + sample bitrate-derived quotas.
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    r2_status = get_r2_storage_status()
    return JsonResponse(
        success_response({
            "storage": r2_status,
            "email_provider": (getattr(settings, "EMAIL_PROVIDER", "brevo") or "brevo"),
            "delivery_mode": get_delivery_mode(),
            "default_from_email": getattr(settings, "DEFAULT_FROM_EMAIL", "Between AI <support@between.indevs.in>"),
            "default_location_mode": "required_gps",
            "supported_location_modes": ["off", "coarse_ip", "optional_gps", "required_gps"],
            "sample_quotas": {
                "30_min": calculate_recording_quota(30),
                "60_min": calculate_recording_quota(60),
                "90_min": calculate_recording_quota(90),
            },
        })
    )
