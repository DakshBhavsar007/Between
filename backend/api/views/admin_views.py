import hmac
import os
import json
import uuid
import logging
from datetime import datetime, timedelta, timezone as dt_timezone
from django.contrib.auth.hashers import check_password
from django.db.models import Count, Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from jose import jwt
from api.models import Company, JobSeekerAccount, Session, SessionRound, SupportTicket, AdminBanLog, DeveloperAccount, AdminAuditLog, AdminUser, GroqApiKey, GeminiProject, AgentModelConfig, Candidate
from api.decorators import require_admin_jwt, require_admin_role, JWT_SECRET, JWT_ALGORITHM, rate_limit_ip, redis_client
from api.utils.security import encrypt_api_key, decrypt_api_key, mask_api_key
from django.utils.html import escape
from django.utils import timezone
from models.schemas import success_response, error_response
from api.services.email_service import (
    send_support_ticket_confirmation,
    send_support_admin_reply_email,
)

logger = logging.getLogger(__name__)


def _is_valid_uuid(val):
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _parse_json_object(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None


def log_admin_action(request, action: str, target_type: str = "", target_id: str = "", details: dict = None):
    """Helper to record server-side admin audit logs."""
    try:
        ip = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip() or request.META.get('REMOTE_ADDR', 'unknown')
        AdminAuditLog.objects.create(
            admin_email=getattr(request, 'admin_email', None) or 'unknown',
            admin_role=getattr(request, 'admin_role', 'super_admin'),
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details or {},
            ip_address=ip
        )
    except Exception as e:
        logger.warning("Failed to log admin action (%s)", type(e).__name__)


@csrf_exempt
def admin_login(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_email = data.get("email")
        password = data.get("password")
        if not isinstance(raw_email, str) or not isinstance(password, str):
            return JsonResponse(error_response("Email and password are required"), status=400)
        email = raw_email.strip().lower()
        if not email or not password:
            return JsonResponse(error_response("Email and password are required"), status=400)

        # Combined IP + email rate limiting (fail closed if Redis unavailable)
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0].strip() or request.META.get('REMOTE_ADDR', 'unknown')
        else:
            ip = request.META.get('REMOTE_ADDR', 'unknown')

        redis_key = f"rl:admin_login:{ip}:{email}"
        if redis_client is None:
            logger.error("Redis rate limit store unavailable in admin_login (redis_client is None)")
            return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        try:
            current = redis_client.incr(redis_key)
        except Exception as rl_err:
            logger.error("Redis rate limit error in admin_login (%s)", type(rl_err).__name__)
            return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        if current == 1:
            try:
                redis_client.expire(redis_key, 60)
            except Exception as rl_err:
                logger.error("Redis rate limit error in admin_login (%s)", type(rl_err).__name__)
                try:
                    redis_client.delete(redis_key)
                except Exception as cleanup_err:
                    logger.warning("Redis rate limit cleanup failed in admin_login (%s)", type(cleanup_err).__name__)
                return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        if current > 5:
            try:
                raw_ttl = redis_client.ttl(redis_key)
                retry_after = int(raw_ttl) if not isinstance(raw_ttl, bool) and int(raw_ttl) > 0 else 60
            except Exception:
                retry_after = 60
            # Mask email for safe logging/debugging: show first 2 chars + domain
            parts = email.split('@') if '@' in email else [email, '']
            masked_email = parts[0][:2] + '***@' + parts[1] if parts[1] else parts[0][:2] + '***'
            return JsonResponse({
                "success": False,
                "error": "Too many requests. Please try again later.",
                "data": {
                    "action": "admin_login",
                    "retry_after_seconds": retry_after,
                    "identifier": masked_email
                }
            }, status=429)

        from api.apps import normalize_admin_email, normalize_admin_password

        admin_email = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
        admin_password = normalize_admin_password(os.getenv("ADMIN_PASSWORD"))

        # 1. Env-configured bootstrap super_admin login (when both env vars are set)
        if admin_email and admin_password:
            if hmac.compare_digest(email.encode("utf-8"), admin_email.encode("utf-8")) and hmac.compare_digest(password.encode("utf-8"), admin_password.encode("utf-8")):
                payload = {
                    "company_id": "admin",
                    "email": admin_email,
                    "role": "super_admin",
                    "is_admin": True,
                    "exp": datetime.now(dt_timezone.utc) + timedelta(minutes=20)
                }
                token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
                return JsonResponse(success_response({
                    "jwt_token": token,
                    "company_id": "admin",
                    "id": "admin",
                    "is_admin": True,
                    "role": "super_admin",
                    "name": "Between Admin",
                    "email": admin_email,
                    "tier": "enterprise"
                }))

        # 2. DB-backed AdminUser login (works whether or not env bootstrap vars are set)
        from django.contrib.auth.hashers import make_password as _dummy_make_password
        from api.models import AdminRole

        admin_user = AdminUser.objects.filter(email__iexact=email, is_active=True).first()
        password_ok = False
        if admin_user and admin_user.password_hash:
            try:
                password_ok = bool(check_password(password, admin_user.password_hash))
            except Exception:
                password_ok = False
        else:
            # Constant-work defense against timing enumeration of active admin emails.
            try:
                check_password(password, _dummy_make_password("timing-defense-placeholder"))
            except Exception:
                pass

        if admin_user and password_ok and admin_user.role in AdminRole.values:
            admin_user.last_login_at = timezone.now()
            admin_user.save(update_fields=["last_login_at"])
            payload = {
                "company_id": "admin",
                "admin_user_id": str(admin_user.id),
                "email": admin_user.email,
                "role": admin_user.role,
                "is_admin": True,
                "exp": datetime.now(dt_timezone.utc) + timedelta(minutes=20)
            }
            token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
            return JsonResponse(success_response({
                "jwt_token": token,
                "company_id": "admin",
                "id": str(admin_user.id),
                "is_admin": True,
                "role": admin_user.role,
                "name": admin_user.full_name or admin_user.email,
                "email": admin_user.email,
                "tier": "enterprise"
            }))

        # If env bootstrap is missing and no active DB admins exist, fail closed with 503.
        if (not admin_email or not admin_password) and not AdminUser.objects.filter(is_active=True).exists():
            logger.error("[SECURITY_ALERT] Bootstrap admin login blocked: ADMIN_EMAIL or ADMIN_PASSWORD is not configured.")
            return JsonResponse(
                error_response("Bootstrap admin authentication is not configured."),
                status=503,
            )

        # Log failed attempt with structured SECURITY_ALERT prefix
        logger.warning("[SECURITY_ALERT] Failed admin login attempt from IP: %s", ip)
        return JsonResponse(error_response("Invalid admin credentials"), status=401)
    except Exception as e:
        logger.error("admin_login failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_admin_role("super_admin", "support_admin")
def admin_dashboard(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        # Seekers details
        seekers_qs = JobSeekerAccount.objects.all().order_by('-created_at')
        seekers_list = []
        for s in seekers_qs:
            seekers_list.append({
                "id": str(s.id),
                "name": s.full_name,
                "email": s.email,
                "tier": s.tier,
                "is_banned": s.is_banned,
                "created_at": s.created_at.isoformat() if s.created_at else None
            })

        # Recruiters details
        companies_qs = Company.objects.all().order_by('-created_at')
        companies_list = []
        for c in companies_qs:
            companies_list.append({
                "id": str(c.id),
                "name": c.name,
                "email": c.email,
                "tier": c.tier,
                "is_banned": c.is_banned,
                "created_at": c.created_at.isoformat() if c.created_at else None
            })

        # Support Tickets
        tickets_list = []
        try:
            tickets_qs = SupportTicket.objects.all().order_by('-created_at')
            for t in tickets_qs:
                seeker_banned = JobSeekerAccount.objects.filter(email=t.email, is_banned=True).exists()
                company_banned = Company.objects.filter(email=t.email, is_banned=True).exists()
                dev_banned = DeveloperAccount.objects.filter(email=t.email, is_banned=True).exists()
                is_banned = seeker_banned or company_banned or dev_banned

                msgs = getattr(t, 'messages', None) or []
                if not msgs and getattr(t, 'message', None):
                    msgs = [{
                        "sender": "user",
                        "sender_name": t.name,
                        "text": t.message,
                        "timestamp": t.created_at.isoformat() if t.created_at else timezone.now().isoformat()
                    }]

                tickets_list.append({
                    "id": str(t.id),
                    "name": t.name,
                    "email": t.email,
                    "subject": t.subject,
                    "message": t.message,
                    "status": t.status,
                    "messages": msgs,
                    "is_user_banned": is_banned,
                    "created_at": t.created_at.isoformat() if t.created_at else None
                })
        except Exception as ticket_err:
            logger.warning("Error fetching support tickets for admin dashboard (%s)", type(ticket_err).__name__)

        stats = {
            "total_seekers": len(seekers_list),
            "total_recruiters": len(companies_list),
            "total_sessions": Session.objects.count(),
            "active_sessions": Session.objects.filter(status="active").count(),
            "open_tickets": sum(1 for t in tickets_list if t["status"] == "open")
        }

        return JsonResponse(success_response({
            "stats": stats,
            "seekers": seekers_list,
            "recruiters": companies_list,
            "tickets": tickets_list
        }))
    except Exception as e:
        logger.error("admin_dashboard failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_admin_role("super_admin")
def ban_unban_user(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        user_type = data.get("type")  # "seeker" or "recruiter" or "developer"
        user_id = data.get("id")
        action = data.get("action")   # "ban" or "unban"

        if not all([user_type, user_id, action]):
            return JsonResponse(error_response("Missing type, id, or action parameter"), status=400)
        if not _is_valid_uuid(user_id):
            return JsonResponse(error_response("Invalid user id format"), status=400)
        if action not in ("ban", "unban"):
            return JsonResponse(error_response("action must be 'ban' or 'unban'"), status=400)

        should_ban = (action == "ban")

        # Prevent self-ban using verified JWT identity (and explicitly configured bootstrap email only).
        from api.apps import normalize_admin_email

        actor_email = (getattr(request, "admin_email", None) or "").strip().lower()
        configured_admin_email = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
        protected_emails = {e for e in (actor_email, configured_admin_email) if e}

        from django.db import transaction
        with transaction.atomic():
            if user_type == "seeker":
                user = JobSeekerAccount.objects.filter(id=user_id).first()
                if not user:
                    return JsonResponse(error_response("Job seeker account not found"), status=404)
                if user.email.strip().lower() in protected_emails:
                    return JsonResponse(error_response("Admin cannot ban themselves"), status=400)
                user.is_banned = should_ban
                user.save(update_fields=['is_banned'])
            elif user_type == "recruiter":
                user = Company.objects.filter(id=user_id).first()
                if not user:
                    return JsonResponse(error_response("Recruiter company not found"), status=404)
                if user.email.strip().lower() in protected_emails:
                    return JsonResponse(error_response("Admin cannot ban themselves"), status=400)
                user.is_banned = should_ban
                user.save(update_fields=['is_banned'])
            elif user_type == "developer":
                user = DeveloperAccount.objects.filter(id=user_id).first()
                if not user:
                    return JsonResponse(error_response("Developer account not found"), status=404)
                if user.email.strip().lower() in protected_emails:
                    return JsonResponse(error_response("Admin cannot ban themselves"), status=400)
                user.is_banned = should_ban
                user.save(update_fields=['is_banned'])
            else:
                return JsonResponse(error_response("Invalid user type"), status=400)

            # NOTE: This is NOT a distributed transaction.
            # The DB save and Redis delete are sequential, independent operations:
            #   1. DB is saved inside transaction.atomic() above.
            #   2. Redis delete fires via transaction.on_commit() — only after the DB commit succeeds.
            # If Redis delete fails (network hiccup etc.), the ban still persists in DB.
            # Worst-case window: stale "false" cache serves for up to 300s TTL.
            # This is logged explicitly so monitoring can detect Redis issues.
            try:
                from api.decorators import redis_client
                cache_key = f"ban_status:{user_type}:{user_id}"
                def _clear_ban_cache():
                    try:
                        redis_client.delete(cache_key)
                    except Exception as inner_err:
                        logger.warning(
                            "[REDIS_CACHE] Failed to delete ban cache key after DB commit. "
                            "Stale cache may serve for up to 300s TTL. (%s)",
                            type(inner_err).__name__
                        )
                transaction.on_commit(_clear_ban_cache)
            except Exception as cache_err:
                logger.warning("Failed to register Redis cache clear on commit (%s)", type(cache_err).__name__)

        # Audit Log
        AdminBanLog.objects.create(
            admin_email=getattr(request, 'admin_email', None) or 'unknown',
            target_type=user_type,
            target_id=user_id,
            action=action
        )

        return JsonResponse(success_response({
            "message": f"Successfully {action}ned user {user_id}",
            "is_banned": should_ban
        }))
    except Exception as e:
        logger.error("ban_unban_user failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_admin_role("super_admin", "support_admin")
def resolve_support_ticket(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        ticket_id = data.get("id")
        if not ticket_id:
            return JsonResponse(error_response("Missing ticket id"), status=400)
        if not _is_valid_uuid(ticket_id):
            return JsonResponse(error_response("Invalid ticket id format"), status=400)

        ticket = SupportTicket.objects.filter(id=ticket_id).first()
        if not ticket:
            return JsonResponse(error_response("Support ticket not found"), status=404)

        ticket.status = "resolved"
        ticket.resolved_at = timezone.now()
        ticket.resolved_by = getattr(request, 'admin_email', None) or 'unknown'
        ticket.save(update_fields=['status', 'resolved_at', 'resolved_by'])

        return JsonResponse(success_response({
            "message": f"Ticket #{str(ticket_id)[:8]} marked as resolved",
            "status": "resolved"
        }))
    except Exception as e:
        logger.error("resolve_support_ticket failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
def create_support_ticket(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip().lower()
        subject = (data.get("subject") or "Account Support Inquiry").strip()
        message = (data.get("message") or "").strip()

        if not all([name, email, message]):
            return JsonResponse(error_response("Name, email, and message are required"), status=400)

        # Combined IP + email rate limiting (fail closed if Redis unavailable)
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0].strip() or request.META.get('REMOTE_ADDR', 'unknown')
        else:
            ip = request.META.get('REMOTE_ADDR', 'unknown')

        redis_key = f"rl:create_ticket:{ip}:{email}"
        if redis_client is None:
            logger.error("Redis rate limit error in create_support_ticket (NoneType)")
            return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        try:
            current = redis_client.incr(redis_key)
        except Exception as rl_err:
            logger.error("Redis rate limit error in create_support_ticket (%s)", type(rl_err).__name__)
            return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        if current == 1:
            try:
                redis_client.expire(redis_key, 60)
            except Exception as rl_err:
                logger.error("Redis rate limit error in create_support_ticket (%s)", type(rl_err).__name__)
                try:
                    redis_client.delete(redis_key)
                except Exception as cleanup_err:
                    logger.warning("Redis rate limit cleanup failed in create_support_ticket (%s)", type(cleanup_err).__name__)
                return JsonResponse(error_response("Rate limiting service temporarily unavailable."), status=503)
        if current > 5:
            try:
                raw_ttl = redis_client.ttl(redis_key)
                retry_after = int(raw_ttl) if not isinstance(raw_ttl, bool) and int(raw_ttl) > 0 else 60
            except Exception:
                retry_after = 60
            # Mask email for safe logging/debugging: show first 2 chars + domain
            parts = email.split('@') if '@' in email else [email, '']
            masked_email = parts[0][:2] + '***@' + parts[1] if parts[1] else parts[0][:2] + '***'
            return JsonResponse({
                "success": False,
                "error": "Too many requests. Please try again later.",
                "data": {
                    "action": "create_support_ticket",
                    "retry_after_seconds": retry_after,
                    "identifier": masked_email
                }
            }, status=429)

        initial_msg = {
            "sender": "user",
            "sender_name": name,
            "text": message,
            "timestamp": timezone.now().isoformat()
        }

        ticket = SupportTicket.objects.create(
            name=name,
            email=email,
            subject=subject,
            message=message,
            status="open",
            messages=[initial_msg],
            user_email=email
        )

        # Trigger confirmation email to user
        try:
            send_support_ticket_confirmation(
                user_email=email,
                user_name=name,
                ticket_id=str(ticket.id),
                subject_text=subject,
                message_text=message
            )
        except Exception as mail_err:
            logger.warning("Support ticket confirmation email failed (%s)", type(mail_err).__name__)

        return JsonResponse(success_response({
            "id": str(ticket.id),
            "ticket": {
                "id": str(ticket.id),
                "name": ticket.name,
                "email": ticket.email,
                "subject": ticket.subject,
                "status": ticket.status,
                "messages": ticket.messages or [],
                "created_at": ticket.created_at.isoformat()
            },
            "message": "Support ticket created successfully"
        }))
    except Exception as e:
        logger.error("create_support_ticket failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(10, 60, "ticket_lookup")
def public_ticket_lookup(request):
    """
    GET /api/v1/support/lookup?ticket_id=...&email=...
    Requires BOTH ticket_id and matching email to prevent IDOR/PII dump & ban oracle.
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        email = (request.GET.get("email") or "").strip().lower()
        ticket_id = (request.GET.get("ticket_id") or "").strip()

        if not email or not ticket_id:
            return JsonResponse(error_response("Both ticket_id and email are required"), status=400)

        if not _is_valid_uuid(ticket_id):
            return JsonResponse(error_response("Invalid ticket_id format"), status=400)
        tickets_qs = SupportTicket.objects.filter(id=ticket_id, email__iexact=email).order_by("-created_at")

        data = []
        for t in tickets_qs:
            msgs = getattr(t, 'messages', None) or []
            if not msgs and getattr(t, 'message', None):
                msgs = [{
                    "sender": "user",
                    "sender_name": t.name,
                    "text": t.message,
                    "timestamp": t.created_at.isoformat() if t.created_at else timezone.now().isoformat()
                }]
            data.append({
                "id": str(t.id),
                "name": t.name,
                "email": t.email,
                "subject": t.subject,
                "status": t.status,
                "messages": msgs,
                "created_at": t.created_at.isoformat() if t.created_at else None
            })

        return JsonResponse(success_response({"tickets": data}))
    except Exception as e:
        logger.error("public_ticket_lookup failed (%s)", type(e).__name__, exc_info=False)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(10, 60, "ticket_reply")
def public_ticket_reply(request, ticket_id):
    """
    POST /api/v1/support/ticket/<ticket_id>/reply
    Requires matching ticket owner email.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(ticket_id):
            return JsonResponse(error_response("Invalid ticket_id format"), status=400)
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        message = (data.get("message") or "").strip()
        email = (data.get("email") or "").strip().lower()
        sender_name = (data.get("sender_name") or "").strip()

        if not message or not email:
            return JsonResponse(error_response("message and email are required"), status=400)

        ticket = SupportTicket.objects.filter(id=ticket_id, email__iexact=email).first()
        if not ticket:
            return JsonResponse(error_response("Ticket not found"), status=404)

        current_msgs = list(ticket.messages or [])
        new_msg = {
            "sender": "user",
            "sender_name": sender_name or ticket.name,
            "text": message,
            "timestamp": timezone.now().isoformat()
        }
        current_msgs.append(new_msg)

        ticket.messages = current_msgs
        if ticket.status == "resolved":
            ticket.status = "open"  # Re-open on new reply
        ticket.save()

        return JsonResponse(success_response({"messages": ticket.messages, "status": ticket.status}))
    except Exception as e:
        logger.error("public_ticket_reply failed (%s)", type(e).__name__, exc_info=False)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin", "support_admin")
def admin_ticket_reply(request):
    """
    POST /api/v1/admin/tickets/reply
    Admin endpoint: Admin posts a reply on a support ticket thread.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        ticket_id = data.get("ticket_id")
        message = (data.get("message") or "").strip()

        if not all([ticket_id, message]):
            return JsonResponse(error_response("Missing ticket_id or message"), status=400)
        if not _is_valid_uuid(ticket_id):
            return JsonResponse(error_response("Invalid ticket_id format"), status=400)

        ticket = SupportTicket.objects.filter(id=ticket_id).first()
        if not ticket:
            return JsonResponse(error_response("Ticket not found"), status=404)

        current_msgs = list(ticket.messages or [])
        admin_name = getattr(request, 'admin_email', 'Admin Support')
        new_msg = {
            "sender": "admin",
            "sender_name": admin_name,
            "text": message,
            "timestamp": timezone.now().isoformat()
        }
        current_msgs.append(new_msg)

        ticket.messages = current_msgs
        ticket.save()

        # Trigger email notification to user
        try:
            send_support_admin_reply_email(
                to_email=ticket.email,
                user_name=ticket.name or "User",
                ticket_id=str(ticket.id),
                ticket_subject=ticket.subject or "Support Request",
                admin_reply_text=message
            )
        except Exception as mail_err:
            logger.warning("Failed to send support admin reply email (%s)", type(mail_err).__name__)

        return JsonResponse(success_response({"messages": ticket.messages, "status": ticket.status}))
    except Exception as e:
        logger.error("admin_ticket_reply failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin")
def admin_unban_from_ticket(request):
    """
    POST /api/v1/admin/tickets/unban
    Admin endpoint: Unbans the user associated with a support ticket and marks ticket resolved.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        ticket_id = data.get("ticket_id")
        if not ticket_id:
            return JsonResponse(error_response("Missing ticket_id"), status=400)
        if not _is_valid_uuid(ticket_id):
            return JsonResponse(error_response("Invalid ticket_id format"), status=400)

        ticket = SupportTicket.objects.filter(id=ticket_id).first()
        if not ticket:
            return JsonResponse(error_response("Ticket not found"), status=404)

        email = ticket.email
        unbanned_any = False

        # Unban across all account types
        seekers = JobSeekerAccount.objects.filter(email=email, is_banned=True)
        for s in seekers:
            s.is_banned = False
            s.save(update_fields=['is_banned'])
            unbanned_any = True

        companies = Company.objects.filter(email=email, is_banned=True)
        for c in companies:
            c.is_banned = False
            c.save(update_fields=['is_banned'])
            unbanned_any = True

        devs = DeveloperAccount.objects.filter(email=email, is_banned=True)
        for d in devs:
            d.is_banned = False
            d.save(update_fields=['is_banned'])
            unbanned_any = True

        # Append system message and invalidate Redis ban cache
        for s in seekers:
            try: redis_client.delete(f"ban_status:seeker:{s.id}")
            except Exception: pass
        for c in companies:
            try: redis_client.delete(f"ban_status:recruiter:{c.id}")
            except Exception: pass
        for d in devs:
            try: redis_client.delete(f"ban_status:developer:{d.id}")
            except Exception: pass
        log_admin_action(request, "unban_from_ticket", "ticket", str(ticket.id), {"unbanned": unbanned_any})
        current_msgs = list(ticket.messages or [])
        system_msg = {
            "sender": "system",
            "sender_name": "System",
            "text": "User account has been successfully UNBANNED by Admin.",
            "timestamp": timezone.now().isoformat()
        }
        current_msgs.append(system_msg)

        ticket.messages = current_msgs
        ticket.status = "resolved"
        ticket.resolved_at = timezone.now()
        ticket.resolved_by = getattr(request, 'admin_email', None) or 'unknown'
        ticket.save()

        return JsonResponse(success_response({
            "message": f"User {email} has been unbanned and ticket resolved",
            "status": "resolved",
            "messages": ticket.messages
        }))
    except Exception as e:
        logger.error("admin_unban_from_ticket failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin", "support_admin")
def admin_llm_status(request):
    """
    GET /api/v1/admin/llm-status — returns all Gemini projects, API keys usage, and Agent model configs.
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        from api.models import GeminiProject, AgentModelConfig
        from agents.llm import _ensure_seeded, _get_pacific_date

        _ensure_seeded()

        projects_data = []
        for p in GeminiProject.objects.all().order_by("name"):
            key_obj = p.keys.first()
            masked_key = (key_obj.key[:8] + "..." + key_obj.key[-4:]) if (key_obj and len(key_obj.key) > 12) else "N/A"
            projects_data.append({
                "id": str(p.id),
                "name": p.name,
                "daily_limit": p.daily_limit,
                "daily_usage": p.daily_usage,
                "rpm_limit": p.rpm_limit,
                "is_active": p.is_active,
                "key_preview": masked_key,
                "last_reset": p.last_reset.isoformat() if p.last_reset else None,
            })

        agents_data = []
        for a in AgentModelConfig.objects.all().order_by("agent_name"):
            agents_data.append({
                "id": str(a.id),
                "agent_name": a.agent_name,
                "display_name": a.display_name,
                "primary_provider": a.primary_provider,
                "fallback_provider": a.fallback_provider,
                "is_active": a.is_active,
            })

        return JsonResponse(success_response({
            "pacific_date": str(_get_pacific_date()),
            "projects": projects_data,
            "agents": agents_data,
        }))
    except Exception as e:
        logger.error("admin_llm_status failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


_ADMIN_SESSION_READ_ROLES = ("super_admin", "hiring_manager", "reviewer", "support_admin")
_ADMIN_SESSION_WRITE_ROLES = frozenset({"super_admin", "admin", "hiring_manager"})
_ALLOWED_SESSION_STATUSES = frozenset({"draft", "active", "closed", "completed", "archived", "analysis"})


def _invalidate_public_jobs_cache_safe():
    """Lazily call sessions.invalidate_public_jobs_cache with a safe fallback."""
    try:
        from api.views.sessions import invalidate_public_jobs_cache
        invalidate_public_jobs_cache()
        return
    except Exception:
        pass
    try:
        from django.core.cache import cache
        if hasattr(cache, "delete_pattern"):
            cache.delete_pattern("public_jobs:*")
    except Exception as cache_err:
        logger.warning("Public jobs cache invalidation fallback failed (%s)", type(cache_err).__name__)


def _serialize_session_round(r):
    return {
        "id": str(r.id),
        "session_id": str(r.session_id),
        "round_type": r.round_type,
        "round_number": r.round_number,
        "name": r.name,
        "time_limit_minutes": r.time_limit_minutes,
        "scheduled_at": r.scheduled_at.isoformat() if r.scheduled_at else None,
        "result_announce_at": r.result_announce_at.isoformat() if r.result_announce_at else None,
        "deadline_at": r.deadline_at.isoformat() if r.deadline_at else None,
        "result_released": bool(r.result_released),
        "late_grace_seconds": r.late_grace_seconds,
        "mcq_question_count": r.mcq_question_count,
        "passing_score": r.passing_score,
        "interview_questions": r.interview_questions if isinstance(r.interview_questions, list) else [],
        "coding_problems": r.coding_problems if isinstance(r.coding_problems, list) else [],
        "human_interview_url": r.human_interview_url or "",
        "human_interview_notes": r.human_interview_notes or "",
        "instructions": r.instructions or "",
        "proctoring_policy": r.proctoring_policy if isinstance(r.proctoring_policy, dict) else {},
        "is_active": bool(r.is_active),
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _serialize_admin_session(s, candidate_count=0, rounds_table_count=0, include_detail=False):
    rounds_list = s.rounds if isinstance(s.rounds, list) else []
    payload = {
        "id": str(s.id),
        "title": s.job_title or s.name,
        "name": s.name,
        "job_title": s.job_title,
        "company_id": str(s.company_id) if s.company_id else None,
        "company_name": s.company.name if s.company_id and s.company else "N/A",
        "status": getattr(s, "status", "active"),
        "work_location": s.work_location or "",
        "stipend_display": s.stipend_display or "",
        "min_salary": s.min_salary,
        "max_salary": s.max_salary,
        "salary_currency": s.salary_currency or "INR",
        "is_internal_recruitment": bool(s.is_internal_recruitment),
        "default_retention_days": s.default_retention_days,
        "candidate_count": candidate_count,
        "rounds_count": len(rounds_list),
        "rounds_table_count": rounds_table_count,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }
    if include_detail:
        rounds_qs = list(SessionRound.objects.filter(session=s).order_by("round_number"))
        payload.update({
            "job_description": s.job_description or "",
            "criteria": s.criteria if isinstance(s.criteria, dict) else {},
            "inferred_skills": s.inferred_skills if isinstance(s.inferred_skills, list) else [],
            "rounds": rounds_list,
            "rounds_table_count": len(rounds_qs),
            "rounds_config": [_serialize_session_round(r) for r in rounds_qs],
        })
    return payload


def _parse_numeric_salary(val, field_name):
    if val is None or val == "":
        return None, None
    if isinstance(val, bool):
        return None, f"{field_name} must be a valid number."
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None, f"{field_name} must be a valid number."
    if num != num or num < 0:
        return None, f"{field_name} must be a non-negative number."
    return num, None


def _validate_admin_session_payload(data, is_create=True):
    """Validate create/update payload for Admin Job/Session CRUD."""
    fields = {}

    if is_create or "name" in data:
        raw_name = data.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return None, "name is required."
        fields["name"] = raw_name.strip()[:255]

    if is_create or "job_title" in data:
        raw_title = data.get("job_title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            return None, "job_title is required."
        fields["job_title"] = raw_title.strip()[:255]

    if is_create or "job_description" in data:
        raw_jd = data.get("job_description")
        if not isinstance(raw_jd, str) or not raw_jd.strip():
            return None, "job_description is required."
        fields["job_description"] = raw_jd.strip()

    if "work_location" in data:
        raw_loc = data.get("work_location")
        if raw_loc is not None and not isinstance(raw_loc, str):
            return None, "work_location must be a string."
        fields["work_location"] = raw_loc.strip()[:255] if raw_loc else ""

    if "stipend_display" in data:
        raw_stipend = data.get("stipend_display")
        if raw_stipend is not None and not isinstance(raw_stipend, str):
            return None, "stipend_display must be a string."
        fields["stipend_display"] = raw_stipend.strip()[:100] if raw_stipend else ""

    if "min_salary" in data:
        min_sal, err = _parse_numeric_salary(data.get("min_salary"), "min_salary")
        if err:
            return None, err
        fields["min_salary"] = min_sal

    if "max_salary" in data:
        max_sal, err = _parse_numeric_salary(data.get("max_salary"), "max_salary")
        if err:
            return None, err
        fields["max_salary"] = max_sal

    if "salary_currency" in data:
        raw_cur = data.get("salary_currency")
        if raw_cur is not None and (not isinstance(raw_cur, str) or len(raw_cur.strip()) > 10):
            return None, "salary_currency must be a string up to 10 characters."
        fields["salary_currency"] = (raw_cur.strip().upper() if raw_cur else "INR")

    if is_create or "status" in data:
        status_val = str(data.get("status") if "status" in data else "draft").strip().lower()
        if status_val not in _ALLOWED_SESSION_STATUSES:
            allowed_str = ", ".join(sorted(_ALLOWED_SESSION_STATUSES))
            return None, f"Invalid status '{status_val}'. Allowed values: {allowed_str}."
        fields["status"] = status_val

    if "criteria" in data:
        criteria = data.get("criteria")
        if criteria is None:
            fields["criteria"] = {}
        elif not isinstance(criteria, dict):
            return None, "criteria must be a JSON object."
        else:
            clean_criteria = dict(criteria)
            for list_key in ("required_skills", "preferred_locations"):
                if list_key in clean_criteria:
                    lv = clean_criteria[list_key]
                    if lv is None:
                        clean_criteria[list_key] = []
                    elif not isinstance(lv, list) or not all(isinstance(item, str) for item in lv):
                        return None, f"criteria.{list_key} must be a list of strings."
                    else:
                        clean_criteria[list_key] = [item.strip() for item in lv if item.strip()]
            if "min_experience" in clean_criteria and clean_criteria["min_experience"] is not None:
                exp_val = clean_criteria["min_experience"]
                if isinstance(exp_val, bool):
                    return None, "criteria.min_experience must be a non-negative number."
                try:
                    exp_num = float(exp_val)
                except (TypeError, ValueError):
                    return None, "criteria.min_experience must be a non-negative number."
                if exp_num != exp_num or exp_num < 0:
                    return None, "criteria.min_experience must be a non-negative number."
                clean_criteria["min_experience"] = exp_num
            for str_key in ("employment_type", "workplace_type"):
                if str_key in clean_criteria and clean_criteria[str_key] is not None:
                    if not isinstance(clean_criteria[str_key], str):
                        return None, f"criteria.{str_key} must be a string."
                    clean_criteria[str_key] = clean_criteria[str_key].strip()
            fields["criteria"] = clean_criteria

    if "is_internal_recruitment" in data:
        fields["is_internal_recruitment"] = bool(data.get("is_internal_recruitment"))

    if "default_retention_days" in data:
        raw_days = data.get("default_retention_days")
        if isinstance(raw_days, bool):
            return None, "default_retention_days must be an integer between 1 and 365."
        try:
            days = int(raw_days)
        except (TypeError, ValueError):
            return None, "default_retention_days must be an integer between 1 and 365."
        if days < 1 or days > 365:
            return None, "default_retention_days must be an integer between 1 and 365."
        fields["default_retention_days"] = days

    return fields, None


def _handle_admin_sessions_list(request):
    status_filter = (request.GET.get("status") or "").strip().lower()
    if status_filter and status_filter not in _ALLOWED_SESSION_STATUSES:
        allowed_str = ", ".join(sorted(_ALLOWED_SESSION_STATUSES))
        return JsonResponse(
            error_response(f"Invalid status filter '{status_filter}'. Allowed values: {allowed_str}."),
            status=400,
        )
    search_q = (request.GET.get("q") or "").strip()

    sessions_qs = Session.objects.select_related("company").order_by("-created_at")
    if status_filter:
        sessions_qs = sessions_qs.filter(status=status_filter)
    if search_q:
        sessions_qs = sessions_qs.filter(
            Q(name__icontains=search_q)
            | Q(job_title__icontains=search_q)
            | Q(work_location__icontains=search_q)
            | Q(company__name__icontains=search_q)
        )

    sessions = list(sessions_qs)
    session_ids = [s.id for s in sessions]
    cand_counts = {}
    round_counts = {}
    if session_ids:
        for row in (
            Candidate.objects.filter(session_id__in=session_ids, deleted_at__isnull=True)
            .values("session_id")
            .annotate(cnt=Count("id"))
        ):
            cand_counts[str(row["session_id"])] = row["cnt"]
        for row in (
            SessionRound.objects.filter(session_id__in=session_ids)
            .values("session_id")
            .annotate(cnt=Count("id"))
        ):
            round_counts[str(row["session_id"])] = row["cnt"]

    results = [
        _serialize_admin_session(
            s,
            candidate_count=cand_counts.get(str(s.id), 0),
            rounds_table_count=round_counts.get(str(s.id), 0),
            include_detail=False,
        )
        for s in sessions
    ]
    return JsonResponse(success_response(results))


@csrf_exempt
@require_admin_role(*_ADMIN_SESSION_READ_ROLES)
def admin_sessions_list(request):
    """GET /api/v1/admin/sessions — list all sessions with stats and optional filters."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        return _handle_admin_sessions_list(request)
    except Exception as e:
        logger.error("admin_sessions_list failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role(*_ADMIN_SESSION_READ_ROLES)
def admin_session_root(request):
    """
    GET  /api/v1/admin/sessions — list all sessions (supports ?status= & ?q=).
    POST /api/v1/admin/sessions — create job/session (super_admin, hiring_manager).
    """
    if request.method == "GET":
        try:
            return _handle_admin_sessions_list(request)
        except Exception as e:
            logger.error("admin_session_root GET failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    if request.method == "POST":
        role = getattr(request, "admin_role", "")
        if role not in _ADMIN_SESSION_WRITE_ROLES:
            return JsonResponse(error_response("Insufficient admin privileges to create sessions."), status=403)
        try:
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp

            company_id = data.get("company_id")
            company_email = (data.get("company_email") or "").strip().lower() if isinstance(data.get("company_email"), str) else ""
            company = None
            if company_id is not None and str(company_id).strip():
                if not _is_valid_uuid(company_id):
                    return JsonResponse(error_response("Invalid company_id format"), status=400)
                company = Company.objects.filter(id=company_id).first()
                if not company:
                    return JsonResponse(error_response("Company not found"), status=404)
            elif company_email:
                company = Company.objects.filter(email__iexact=company_email).first()
                if not company:
                    return JsonResponse(error_response("Company not found"), status=404)
            else:
                return JsonResponse(error_response("A valid company_id or company_email is required."), status=400)

            fields, val_err = _validate_admin_session_payload(data, is_create=True)
            if val_err:
                return JsonResponse(error_response(val_err), status=400)

            min_sal = fields.get("min_salary")
            max_sal = fields.get("max_salary")
            if min_sal is not None and max_sal is not None and max_sal < min_sal:
                return JsonResponse(error_response("max_salary cannot be less than min_salary."), status=400)

            session = Session.objects.create(company=company, **fields)
            _invalidate_public_jobs_cache_safe()
            log_admin_action(
                request,
                "admin_create_session",
                target_type="session",
                target_id=str(session.id),
                details={
                    "company_id": str(company.id),
                    "job_title": session.job_title,
                    "status": session.status,
                    "is_internal_recruitment": bool(session.is_internal_recruitment),
                },
            )
            return JsonResponse(
                success_response(_serialize_admin_session(session, candidate_count=0, include_detail=True)),
                status=201,
            )
        except Exception as e:
            logger.error("admin_session_root POST failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role(*_ADMIN_SESSION_READ_ROLES)
def admin_session_detail(request, session_id):
    """
    GET    /api/v1/admin/sessions/<session_id> — full detail + rounds_config + candidate_count.
    PATCH  /api/v1/admin/sessions/<session_id> — edit details / status (super_admin, hiring_manager).
    DELETE /api/v1/admin/sessions/<session_id> — soft-archive (status='archived', super_admin, hiring_manager).
    """
    if not _is_valid_uuid(session_id):
        return JsonResponse(error_response("Invalid session ID format"), status=400)

    try:
        session = Session.objects.select_related("company").filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        cand_count = Candidate.objects.filter(session=session, deleted_at__isnull=True).count()

        if request.method == "GET":
            return JsonResponse(
                success_response(_serialize_admin_session(session, candidate_count=cand_count, include_detail=True))
            )

        role = getattr(request, "admin_role", "")
        if role not in _ADMIN_SESSION_WRITE_ROLES:
            return JsonResponse(error_response("Insufficient admin privileges to modify sessions."), status=403)

        if request.method == "PATCH":
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp

            fields, val_err = _validate_admin_session_payload(data, is_create=False)
            if val_err:
                return JsonResponse(error_response(val_err), status=400)

            update_fields = []
            if "company_id" in data and data["company_id"] is not None:
                if not _is_valid_uuid(data["company_id"]):
                    return JsonResponse(error_response("Invalid company_id format"), status=400)
                company = Company.objects.filter(id=data["company_id"]).first()
                if not company:
                    return JsonResponse(error_response("Company not found"), status=404)
                session.company = company
                update_fields.append("company")

            eff_min = fields.get("min_salary", session.min_salary)
            eff_max = fields.get("max_salary", session.max_salary)
            if eff_min is not None and eff_max is not None and eff_max < eff_min:
                return JsonResponse(error_response("max_salary cannot be less than min_salary."), status=400)

            previous_status = session.status
            for key, value in fields.items():
                setattr(session, key, value)
                update_fields.append(key)

            if update_fields:
                session.updated_at = timezone.now()
                update_fields.append("updated_at")
                session.save(update_fields=list(dict.fromkeys(update_fields)))
                _invalidate_public_jobs_cache_safe()

            log_admin_action(
                request,
                "admin_update_session",
                target_type="session",
                target_id=str(session.id),
                details={
                    "updated_fields": sorted(set(update_fields)),
                    "previous_status": previous_status,
                    "status": session.status,
                },
            )
            return JsonResponse(
                success_response(_serialize_admin_session(session, candidate_count=cand_count, include_detail=True))
            )

        if request.method == "DELETE":
            previous_status = session.status
            session.status = "archived"
            session.updated_at = timezone.now()
            session.save(update_fields=["status", "updated_at"])
            _invalidate_public_jobs_cache_safe()
            log_admin_action(
                request,
                "admin_archive_session",
                target_type="session",
                target_id=str(session.id),
                details={
                    "previous_status": previous_status,
                    "status": "archived",
                    "candidate_count": cand_count,
                },
            )
            return JsonResponse(
                success_response({
                    "id": str(session.id),
                    "status": "archived",
                    "candidate_count": cand_count,
                    "message": "Session archived",
                })
            )

        return JsonResponse(error_response("Method not allowed"), status=405)
    except Exception as e:
        logger.error("admin_session_detail failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role(*_ADMIN_SESSION_READ_ROLES)
def admin_session_rounds(request, session_id):
    """
    GET  /api/v1/admin/sessions/<session_id>/rounds — list SessionRound ordered by round_number.
    POST /api/v1/admin/sessions/<session_id>/rounds — configure rounds via round_views.configure_session_rounds_data.
    """
    if not _is_valid_uuid(session_id):
        return JsonResponse(error_response("Invalid session ID format"), status=400)

    try:
        session = Session.objects.select_related("company").filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        if request.method == "GET":
            rounds_qs = SessionRound.objects.filter(session=session).order_by("round_number")
            return JsonResponse(
                success_response({
                    "session_id": str(session.id),
                    "rounds": [_serialize_session_round(r) for r in rounds_qs],
                })
            )

        if request.method == "POST":
            role = getattr(request, "admin_role", "")
            if role not in _ADMIN_SESSION_WRITE_ROLES:
                return JsonResponse(error_response("Insufficient admin privileges to configure rounds."), status=403)

            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp

            rounds_list = data.get("rounds")
            if not isinstance(rounds_list, list):
                return JsonResponse(error_response("rounds must be a list."), status=400)

            from api.views.round_views import (
                configure_session_rounds_data,
                session_has_dependent_round_records,
            )

            created_rounds, status_code, error_msg = configure_session_rounds_data(session, rounds_list)
            if status_code != 200 or error_msg:
                if status_code == 409:
                    return JsonResponse(
                        {
                            **error_response(error_msg or "Cannot replace rounds."),
                            "code": "destructive_round_replacement_blocked",
                            "dependent_records": session_has_dependent_round_records(session),
                        },
                        status=409,
                    )
                return JsonResponse(error_response(error_msg or "Invalid rounds configuration."), status=status_code)

            log_admin_action(
                request,
                "admin_configure_session_rounds",
                target_type="session",
                target_id=str(session.id),
                details={"rounds_count": len(created_rounds or [])},
            )
            rounds_qs = SessionRound.objects.filter(session=session).order_by("round_number")
            return JsonResponse(
                success_response({
                    "session_id": str(session.id),
                    "rounds_created": len(created_rounds or []),
                    "rounds": [_serialize_session_round(r) for r in rounds_qs],
                })
            )

        return JsonResponse(error_response("Method not allowed"), status=405)
    except ValueError as ve:
        return JsonResponse(error_response(str(ve) or "Invalid rounds configuration"), status=400)
    except Exception as e:
        status_code = getattr(e, "status_code", None)
        if isinstance(status_code, int) and 400 <= status_code < 500:
            body = error_response(str(e))
            code = getattr(e, "code", None)
            if code:
                body["code"] = code
            dep = getattr(e, "dependent_records", None)
            if dep:
                body["dependent_records"] = dep
            return JsonResponse(body, status=status_code)
        logger.error("admin_session_rounds failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin")
def admin_audit_logs(request):
    """GET /api/v1/admin/audit-logs — paginated admin action logs."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        try:
            page = int(request.GET.get("page", 1))
            limit = int(request.GET.get("limit", 50))
        except (ValueError, TypeError):
            return JsonResponse(error_response("Invalid pagination parameters"), status=400)
        offset = (page - 1) * limit

        logs_qs = AdminAuditLog.objects.all().order_by("-timestamp")
        total = logs_qs.count()
        logs_page = logs_qs[offset:offset + limit]

        data = []
        for l in logs_page:
            data.append({
                "id": str(l.id),
                "admin_email": l.admin_email,
                "admin_role": l.admin_role,
                "action": l.action,
                "target_type": l.target_type,
                "target_id": l.target_id,
                "details": l.details,
                "ip_address": l.ip_address,
                "timestamp": l.timestamp.isoformat() if l.timestamp else None
            })
        return JsonResponse(success_response({"total": total, "page": page, "logs": data}))
    except Exception as e:
        logger.error("admin_audit_logs failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin")
def admin_groq_keys(request):
    """GET/POST/DELETE /api/v1/admin/groq-keys — manage encrypted Groq API keys."""
    if request.method == "GET":
        try:
            keys = GroqApiKey.objects.all().order_by("-created_at")
            results = []
            for k in keys:
                dec = decrypt_api_key(k.encrypted_key)
                results.append({
                    "id": str(k.id),
                    "label": k.label,
                    "masked_key": mask_api_key(dec),
                    "is_active": k.is_active,
                    "usage_count": k.usage_count,
                    "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                    "created_at": k.created_at.isoformat() if k.created_at else None
                })
            return JsonResponse(success_response(results))
        except Exception as e:
            logger.error("admin_groq_keys GET failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    elif request.method == "POST":
        try:
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp
            raw_key = (data.get("key") or "").strip()
            label = (data.get("label") or "Groq Key").strip()
            if not raw_key:
                return JsonResponse(error_response("API key string is required"), status=400)

            enc = encrypt_api_key(raw_key)
            obj = GroqApiKey.objects.create(
                encrypted_key=enc,
                label=label,
                is_active=True
            )
            log_admin_action(request, "add_groq_key", target_type="groq_key", target_id=str(obj.id), details={"label": label})

            return JsonResponse(success_response({
                "id": str(obj.id),
                "label": obj.label,
                "masked_key": mask_api_key(raw_key),
                "is_active": obj.is_active,
                "usage_count": 0
            }))
        except Exception as e:
            logger.error("admin_groq_keys POST failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    elif request.method == "DELETE":
        try:
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp
            key_id = data.get("id")
            if not key_id:
                return JsonResponse(error_response("Key id required"), status=400)
            if not _is_valid_uuid(key_id):
                return JsonResponse(error_response("Invalid key id format"), status=400)

            k = GroqApiKey.objects.filter(id=key_id).first()
            if not k:
                return JsonResponse(error_response("Groq key not found"), status=404)

            k.is_active = False
            k.save(update_fields=["is_active"])
            log_admin_action(request, "deactivate_groq_key", target_type="groq_key", target_id=str(k.id))
            return JsonResponse(success_response({"message": "Groq API key deactivated"}))
        except Exception as e:
            logger.error("admin_groq_keys DELETE failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    return JsonResponse(error_response("Method not allowed"), status=405)


@csrf_exempt
@require_admin_role("super_admin")
def admin_toggle_gemini_project(request):
    """PATCH /api/v1/admin/gemini-projects — toggle active state or limits of a Gemini project."""
    if request.method != "PATCH":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        project_id = data.get("id")
        is_active = data.get("is_active")
        if not _is_valid_uuid(project_id):
            return JsonResponse(error_response("Invalid project id format"), status=400)

        project = GeminiProject.objects.filter(id=project_id).first()
        if not project:
            return JsonResponse(error_response("Gemini project not found"), status=404)

        if is_active is not None:
            project.is_active = bool(is_active)

        if "daily_limit" in data:
            try:
                project.daily_limit = int(data["daily_limit"])
            except (ValueError, TypeError):
                return JsonResponse(error_response("Invalid daily_limit"), status=400)

        project.save()
        log_admin_action(request, "update_gemini_project", target_type="gemini_project", target_id=str(project.id), details=data)

        return JsonResponse(success_response({
            "id": str(project.id),
            "name": project.name,
            "is_active": project.is_active,
            "daily_limit": project.daily_limit
        }))
    except Exception as e:
        logger.error("admin_toggle_gemini_project failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_admin_role("super_admin")
def admin_update_agent_config(request):
    """PATCH /api/v1/admin/agent-config — update primary/fallback provider for an agent."""
    if request.method != "PATCH":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        agent_id = data.get("id")
        agent_name = data.get("agent_name")
        primary_provider = data.get("primary_provider")
        fallback_provider = data.get("fallback_provider")

        agent = None
        if agent_id:
            if not _is_valid_uuid(agent_id):
                return JsonResponse(error_response("Invalid agent id format"), status=400)
            agent = AgentModelConfig.objects.filter(id=agent_id).first()
        elif agent_name:
            agent = AgentModelConfig.objects.filter(agent_name=agent_name).first()

        if not agent:
            return JsonResponse(error_response("Agent config not found"), status=404)

        if primary_provider:
            agent.primary_provider = primary_provider
        if fallback_provider:
            agent.fallback_provider = fallback_provider
        if "is_active" in data:
            agent.is_active = bool(data["is_active"])

        agent.save()
        log_admin_action(request, "update_agent_config", target_type="agent_config", target_id=str(agent.id), details=data)

        return JsonResponse(success_response({
            "id": str(agent.id),
            "agent_name": agent.agent_name,
            "primary_provider": agent.primary_provider,
            "fallback_provider": agent.fallback_provider,
            "is_active": agent.is_active
        }))
    except Exception as e:
        logger.error("admin_update_agent_config failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


