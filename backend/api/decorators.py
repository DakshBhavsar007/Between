import os
import calendar
import hashlib
import uuid
import redis
import logging
from datetime import datetime
from functools import wraps
from types import SimpleNamespace
from django.http import JsonResponse
from django.utils import timezone
from jose import jwt, JWTError

from api.models import Company, APIKey, DeveloperAccount, DeveloperAPIKey, EmbedToken

logger = logging.getLogger(__name__)

TIER_LIMITS = {
  "free":       {"parse": 100,   "match": 50,    "chat": 20,    "scan": 0},
  "starter":    {"parse": 1000,  "match": 500,   "chat": 200,   "scan": 100},
  "business":   {"parse": 10000, "match": -1,    "chat": -1,    "scan": 1000},
  "enterprise": {"parse": -1,    "match": -1,    "chat": -1,    "scan": -1}
}

TIER_ORDER = {"free": 0, "starter": 1, "business": 2, "enterprise": 3}

def _get_required_jwt_secret() -> str:
    """Fail closed if JWT_SECRET is missing, empty, or whitespace-only (no fallback)."""
    secret = os.getenv("JWT_SECRET")
    if not secret or not secret.strip():
        raise RuntimeError(
            "JWT_SECRET environment variable is missing, empty, or whitespace-only. "
            "Configure JWT_SECRET before using authentication decorators."
        )
    return secret


JWT_SECRET = _get_required_jwt_secret()
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")

redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
if redis_url.startswith("rediss://") and "ssl_cert_reqs" not in redis_url:
    if "?" in redis_url:
        redis_url += "&ssl_cert_reqs=none"
    else:
        redis_url += "?ssl_cert_reqs=none"

redis_client = redis.from_url(redis_url)

def check_token_blacklist(token: str):
    """Fail-closed JWT revocation check.

    Returns `(True, JsonResponse)` when revoked (401) or Redis is unavailable (503).
    Returns `(False, None)` when Redis is healthy and token is not blacklisted.
    """
    if redis_client is None:
        logger.error("JWT revocation store unavailable (redis_client is None)")
        return True, JsonResponse({
            "success": False,
            "data": None,
            "error": "Authentication service temporarily unavailable."
        }, status=503)
    try:
        if redis_client.exists(f"blacklist:{token}"):
            return True, JsonResponse({
                "success": False,
                "data": None,
                "error": "Token has been blacklisted (logged out)"
            }, status=401)
        return False, None
    except Exception as exc:
        logger.error("JWT revocation store unavailable (%s)", type(exc).__name__)
        return True, JsonResponse({
            "success": False,
            "data": None,
            "error": "Authentication service temporarily unavailable."
        }, status=503)


def verify_api_key_helper(request, allow_embed_widget=False):
    """
    Authenticates via X-API-Key header, query param (secret_key only — never public_key),
    or Bearer JWT token.
    Stashes the validated company on request.company.
    Stashes the resolved api_key object on request.company._api_key_obj for rate limits.
    Embed widget JWTs are rejected everywhere except when allow_embed_widget=True
    (strictly POST /api/v1/parse with an active EmbedToken carrying 'upload').
    """
    # 1. API Key from header or query param (secret_key ONLY; public_key never grants API access)
    x_api_key = request.headers.get("X-API-Key", "")
    if not x_api_key:
        x_api_key = request.GET.get("x_api_key", "")
    if x_api_key:
        # Check standard recruiter secret keys
        api_key_obj = APIKey.objects.filter(secret_key=x_api_key, is_active=True).first()
        if api_key_obj:
            company = Company.objects.filter(id=api_key_obj.company_id, is_active=True).first()
            if company and not getattr(company, "is_banned", False):
                api_key_obj.last_used_at = timezone.now()
                api_key_obj.save(update_fields=['last_used_at'])
                company._api_key_obj = api_key_obj
                request.company = company
                return True

        # Check developer secret keys
        dev_key_obj = DeveloperAPIKey.objects.filter(secret_key=x_api_key, is_active=True).first()
        if dev_key_obj:
            dev_acc = dev_key_obj.developer
            if getattr(dev_acc, "is_banned", False):
                return False
            company = Company.objects.filter(email=dev_acc.email).first()
            if not company:
                company = Company.objects.create(
                    email=dev_acc.email,
                    name=dev_acc.company_name,
                    password_hash=dev_acc.password_hash,
                    tier=dev_acc.tier,
                    is_active=True,
                )
            elif getattr(company, "is_banned", False):
                return False
            dev_key_obj.last_used_at = timezone.now()
            dev_key_obj.save(update_fields=['last_used_at'])
            company._api_key_obj = dev_key_obj
            request.company = company
            return True

    # 2. JWT Bearer token
    token = ""
    auth_header = request.headers.get("Authorization", "")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    else:
        token = request.GET.get("token", "")
        if not token:
            token = request.GET.get("jwt", "")
            
    if token and token != "undefined" and token != "null":
        blocked, bl_resp = check_token_blacklist(token)
        if blocked:
            if bl_resp.status_code == 503:
                request._auth_unavailable_response = bl_resp
            return False
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            company_id = payload.get("company_id")
            if company_id:
                company = Company.objects.filter(id=company_id, is_active=True).first()
                if company and not getattr(company, "is_banned", False):
                    # Try to find default api key for rate-limit tracking
                    api_key_obj = APIKey.objects.filter(company_id=company.id, is_active=True).first()
                    company._api_key_obj = api_key_obj
                    request.company = company
                    return True

            developer_id = payload.get("developer_id")
            if developer_id and payload.get("scope") == "embed_widget":
                if not allow_embed_widget:
                    return False
                if request.method != "POST" or request.path.rstrip("/") != "/api/v1/parse":
                    return False
                embed_token_id = payload.get("embed_token_id")
                if not embed_token_id:
                    return False
                embed_tok = EmbedToken.objects.filter(
                    id=embed_token_id,
                    developer_id=developer_id,
                    is_active=True,
                ).first()
                if not embed_tok:
                    return False
                if embed_tok.expires_at and embed_tok.expires_at <= timezone.now():
                    return False
                perms = embed_tok.permissions if isinstance(embed_tok.permissions, list) else []
                if "upload" not in perms:
                    request._embed_denied_error = "Embed token does not have upload permission."
                    return False
                dev_acc = DeveloperAccount.objects.filter(id=developer_id).first()
                if not dev_acc or getattr(dev_acc, "is_banned", False):
                    return False
                dev_key_obj = DeveloperAPIKey.objects.filter(
                    developer_id=dev_acc.id, environment="production", is_active=True
                ).first()
                if not dev_key_obj:
                    dev_key_obj = DeveloperAPIKey.objects.filter(
                        developer_id=dev_acc.id, is_active=True
                    ).first()
                if not dev_key_obj:
                    dev_key_obj = SimpleNamespace(
                        secret_key=f"embed:{embed_tok.id}",
                        environment="production",
                    )
                request.company = SimpleNamespace(
                    id=None,
                    name=dev_acc.company_name,
                    email=dev_acc.email,
                    tier=dev_acc.tier,
                    is_banned=False,
                    _api_key_obj=dev_key_obj,
                )
                request._embed_token = embed_tok
                return True

            if developer_id and payload.get("scope") != "embed_widget":
                dev_acc = DeveloperAccount.objects.filter(id=developer_id).first()
                if dev_acc and not getattr(dev_acc, "is_banned", False):
                    company = Company.objects.filter(email=dev_acc.email).first()
                    if not company:
                        company = Company.objects.create(
                            email=dev_acc.email,
                            name=dev_acc.company_name,
                            password_hash=dev_acc.password_hash,
                            tier=dev_acc.tier,
                            is_active=True,
                        )
                    elif getattr(company, "is_banned", False):
                        return False
                    
                    # Try to find an active developer key for rate-limit tracking (prioritize production)
                    dev_key_obj = DeveloperAPIKey.objects.filter(developer_id=dev_acc.id, environment="production", is_active=True).first()
                    if not dev_key_obj:
                        dev_key_obj = DeveloperAPIKey.objects.filter(developer_id=dev_acc.id, is_active=True).first()
                    
                    company._api_key_obj = dev_key_obj
                    request.company = company
                    return True
        except JWTError:
            pass

    return False


def require_api_key(view_func):
    """Decorator to enforce API Key or JWT authentication."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not verify_api_key_helper(request):
            unavailable = getattr(request, "_auth_unavailable_response", None)
            if unavailable is not None:
                return unavailable
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid or missing authentication"
            }, status=401)
        if getattr(request.company, "is_banned", False):
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "You are banned by admin. Please contact support."
            }, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped_view


def require_embed_or_api_key(view_func):
    """Allow standard API Key/JWT auth OR scoped embed_widget JWT strictly for POST /api/v1/parse."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not verify_api_key_helper(request, allow_embed_widget=True):
            unavailable = getattr(request, "_auth_unavailable_response", None)
            if unavailable is not None:
                return unavailable
            denied = getattr(request, "_embed_denied_error", None)
            if denied:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": denied,
                }, status=403)
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid or missing authentication"
            }, status=401)
        if getattr(request.company, "is_banned", False):
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "You are banned by admin. Please contact support."
            }, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped_view


def require_recruiter_jwt(view_func):
    """Decorator to enforce JWT Bearer token (recruiter dashboard)."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        token = ""
        auth_header = request.headers.get("Authorization", "")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        else:
            token = request.GET.get("token", "")
            if not token:
                token = request.GET.get("jwt", "")
                
        if not token or token == "undefined" or token == "null":
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid token format"
            }, status=401)
            
        blocked, bl_resp = check_token_blacklist(token)
        if blocked:
            return bl_resp

        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            company_id = payload.get("company_id")
            if not company_id:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Invalid token payload"
                }, status=401)
        except JWTError:
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid or expired token"
            }, status=401)

        # Check Redis Cache for ban status
        ban_status_key = f"ban_status:recruiter:{company_id}"
        try:
            ban_cached = redis_client.get(ban_status_key)
            if ban_cached == b"true":
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "You are banned by admin. Please contact support."
                }, status=403)
        except Exception:
            ban_cached = None

        company = Company.objects.filter(id=company_id, is_active=True).first()
        if not company:
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Company not found or inactive"
            }, status=401)

        if getattr(company, "is_banned", False):
            try:
                redis_client.setex(ban_status_key, 300, "true")
            except Exception:
                pass
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "You are banned by admin. Please contact support."
            }, status=403)
        else:
            if ban_cached is None:
                try:
                    redis_client.setex(ban_status_key, 300, "false")
                except Exception:
                    pass

        request.company = company
        return view_func(request, *args, **kwargs)
    return _wrapped_view

require_company_jwt = require_recruiter_jwt


def require_developer_jwt(view_func):
    """Decorator to enforce Developer JWT (developer portal)."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        try:
            auth_header = request.headers.get("Authorization", "")
            if not auth_header or not auth_header.startswith("Bearer "):
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Invalid token format"
                }, status=401)
                
            token = auth_header.split(" ", 1)[1].strip()
            blocked, bl_resp = check_token_blacklist(token)
            if blocked:
                return bl_resp

            try:
                payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
                if payload.get("scope") == "embed_widget":
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Scoped embed tokens cannot access developer management endpoints."
                    }, status=403)
                developer_id = payload.get("developer_id")
                if not developer_id:
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid token payload"
                    }, status=401)
            except JWTError:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Invalid or expired token"
                }, status=401)

            # Check Redis Cache for ban status
            ban_status_key = f"ban_status:developer:{developer_id}"
            try:
                ban_cached = redis_client.get(ban_status_key)
                if ban_cached == b"true":
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "You are banned by admin. Please contact support."
                    }, status=403)
            except Exception:
                ban_cached = None

            try:
                developer = DeveloperAccount.objects.filter(id=developer_id).first()
            except Exception:
                developer = None

            if not developer:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Developer not found"
                }, status=401)

            if getattr(developer, "is_banned", False):
                try:
                    redis_client.setex(ban_status_key, 300, "true")
                except Exception:
                    pass
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "You are banned by admin. Please contact support."
                }, status=403)
            else:
                if ban_cached is None:
                    try:
                        redis_client.setex(ban_status_key, 300, "false")
                    except Exception:
                        pass

            request.developer = developer
            return view_func(request, *args, **kwargs)
        except Exception as err:
            logger.error("Error in require_developer_jwt (%s)", type(err).__name__)
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid or expired token"
            }, status=401)
    return _wrapped_view


def check_rate_limit(action: str):
    """Decorator factory to check Redis API usage rate limits."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            # Assumes require_api_key decorator has run or we verify it now
            if not hasattr(request, 'company'):
                if not verify_api_key_helper(request):
                    unavailable = getattr(request, "_auth_unavailable_response", None)
                    if unavailable is not None:
                        return unavailable
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid or missing authentication"
                    }, status=401)

            company = request.company
            if company is None:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Invalid or missing authentication",
                }, status=401)

            api_key = getattr(company, '_api_key_obj', None)
            has_api_key_credential = bool(
                request.headers.get("X-API-Key") or request.GET.get("x_api_key")
            )

            if api_key is None:
                if has_api_key_credential:
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid or missing authentication",
                    }, status=401)
                company_id = getattr(company, "id", None)
                if (
                    company_id is None
                    or isinstance(company_id, bool)
                    or not isinstance(company_id, (str, int, uuid.UUID))
                ):
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid or missing authentication",
                    }, status=401)
                company_id_str = str(company_id).strip()
                if not company_id_str or any(ord(ch) < 32 or ord(ch) == 127 for ch in company_id_str):
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid or missing authentication",
                    }, status=401)
                rate_limit_subject = f"acct:{company_id_str}"
                is_test_key = False
            else:
                secret_key = getattr(api_key, "secret_key", None)
                if (
                    not isinstance(secret_key, str)
                    or not secret_key.strip()
                    or secret_key != secret_key.strip()
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in secret_key)
                ):
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Invalid or missing authentication",
                    }, status=401)
                # Preserve rl:{secret_key}:{year_month}:{action} because
                # recruiter_auth.get_api_keys reads it and test_hotfix_phase3h
                # asserts rl:embed:{embed_token_id}:{year_month}:parse.
                rate_limit_subject = secret_key
                is_test_key = getattr(api_key, 'environment', '') == 'test'

            tier = getattr(company, "tier", None) or "free"
            if is_test_key:
                action_limit = 50
            else:
                limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
                action_limit = limits.get(action, 0)
            
            if action_limit == -1 and not is_test_key:
                return view_func(request, *args, **kwargs)

            now = datetime.now()
            year_month = now.strftime("%Y-%m")
            redis_key = f"rl:{rate_limit_subject}:{year_month}:{action}"

            if redis_client is None:
                logger.error("Rate limit store unavailable (redis_client is None)")
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Rate limiting service temporarily unavailable.",
                }, status=503)

            try:
                used = redis_client.incr(redis_key)
            except Exception as exc:
                logger.error("Rate limit store unavailable on INCR (%s)", type(exc).__name__)
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Rate limiting service temporarily unavailable.",
                }, status=503)

            if used == 1:
                last_day = calendar.monthrange(now.year, now.month)[1]
                end_of_month = datetime(now.year, now.month, last_day, 23, 59, 59)
                ttl = max(1, int((end_of_month - now).total_seconds()))
                try:
                    redis_client.expire(redis_key, ttl)
                except Exception as exc:
                    logger.error("Rate limit store unavailable on EXPIRE (%s)", type(exc).__name__)
                    try:
                        redis_client.delete(redis_key)
                    except Exception as cleanup_exc:
                        logger.warning("Rate limit cleanup DELETE failed (%s)", type(cleanup_exc).__name__)
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Rate limiting service temporarily unavailable.",
                    }, status=503)

            if used > action_limit:
                try:
                    redis_client.decr(redis_key)
                except Exception as exc:
                    logger.warning("Rate limit counter rollback DECR failed (%s)", type(exc).__name__)
                return JsonResponse({
                    "success": False,
                    "error": f"Monthly {action} limit reached",
                    "data": {
                        "limit": action_limit,
                        "used": min(used - 1, action_limit),
                        "tier": tier,
                        "resets_on": "first of next month",
                        "upgrade_url": "/developer/portal/billing"
                    }
                }, status=429)

            # R4: Send 80% quota warning email to recruiter (only once, at exactly 80%)
            if action == "parse" and action_limit > 0:
                warning_threshold = int(action_limit * 0.8)
                if used == warning_threshold:
                    try:
                        from api.services.email_service import send_parse_quota_warning_to_recruiter
                        recruiter_email = getattr(company, 'email', None)
                        if recruiter_email:
                            last_day = calendar.monthrange(now.year, now.month)[1]
                            resets_on = f"{now.strftime('%B')} {last_day}, {now.year}"
                            send_parse_quota_warning_to_recruiter(
                                recruiter_email=recruiter_email,
                                company_name=company.name,
                                used=used,
                                limit=action_limit,
                                tier=tier,
                                resets_on=resets_on,
                            )
                    except Exception as r4_err:
                        logger.warning("R4 quota warning email failed (%s)", type(r4_err).__name__)

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


def require_tier(minimum_tier: str):
    """Decorator factory to enforce a minimum developer tier."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not hasattr(request, 'developer'):
                # Call developer jwt validator if not already run
                auth_header = request.headers.get("Authorization", "")
                if not auth_header or not auth_header.startswith("Bearer "):
                    return JsonResponse({"success": False, "error": "Invalid token format"}, status=401)
                token = auth_header.split(" ", 1)[1].strip()
                blocked, bl_resp = check_token_blacklist(token)
                if blocked:
                    return bl_resp
                try:
                    payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
                    if payload.get("scope") == "embed_widget" or payload.get("purpose"):
                        return JsonResponse({"success": False, "error": "Insufficient token scope"}, status=403)
                    developer_id = payload.get("developer_id")
                    developer = DeveloperAccount.objects.filter(id=developer_id).first()
                    if not developer:
                        return JsonResponse({"success": False, "error": "Developer not found"}, status=401)
                    if getattr(developer, "is_banned", False):
                        return JsonResponse({"success": False, "error": "You are banned by admin. Please contact support."}, status=403)
                    request.developer = developer
                except JWTError:
                    return JsonResponse({"success": False, "error": "Invalid or expired token"}, status=401)

            developer = request.developer
            minimum_rank = TIER_ORDER.get(minimum_tier, 0)
            current_rank = TIER_ORDER.get(developer.tier or "free", 0)
            
            if current_rank < minimum_rank:
                return JsonResponse({
                    "success": False,
                    "error": "Insufficient tier level"
                }, status=403)
                
            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


def rate_limit_ip(limit: int, period_seconds: int, action_name: str):
    """
    Decorator to limit requests by client IP.
    Returns 429 if the request count exceeds 'limit' within 'period_seconds'.
    Fails closed with 503 if the Redis rate-limit store is unavailable.
    """
    safe_period = max(1, int(period_seconds))

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            ip = ""
            x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
            if isinstance(x_forwarded_for, str) and x_forwarded_for.strip():
                ip = x_forwarded_for.split(",", 1)[0].strip()
            if not ip:
                remote_addr = request.META.get("REMOTE_ADDR")
                if isinstance(remote_addr, str) and remote_addr.strip():
                    ip = remote_addr.strip()
            if not ip:
                ip = "unknown"
            elif len(ip) > 64 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in ip):
                ip = hashlib.sha256(ip.encode("utf-8", errors="ignore")).hexdigest()

            redis_key = f"ip_limit:{action_name}:{ip}"

            if redis_client is None:
                logger.error("IP rate limit store unavailable (redis_client is None)")
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Rate limiting service temporarily unavailable.",
                }, status=503)

            try:
                current = redis_client.incr(redis_key)
            except Exception as exc:
                logger.error("IP rate limit store unavailable (%s)", type(exc).__name__)
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Rate limiting service temporarily unavailable.",
                }, status=503)

            if current == 1:
                try:
                    redis_client.expire(redis_key, safe_period)
                except Exception as exc:
                    logger.error("IP rate limit store unavailable (%s)", type(exc).__name__)
                    try:
                        redis_client.delete(redis_key)
                    except Exception as cleanup_exc:
                        logger.warning("IP rate limit cleanup DELETE failed (%s)", type(cleanup_exc).__name__)
                    return JsonResponse({
                        "success": False,
                        "data": None,
                        "error": "Rate limiting service temporarily unavailable.",
                    }, status=503)

            if current > limit:
                retry_after = safe_period
                try:
                    ttl_val = redis_client.ttl(redis_key)
                    if isinstance(ttl_val, (int, float)) and not isinstance(ttl_val, bool) and ttl_val > 0:
                        retry_after = int(ttl_val)
                except Exception as exc:
                    logger.warning("IP rate limit TTL lookup failed (%s)", type(exc).__name__)
                    retry_after = safe_period
                return JsonResponse({
                    "success": False,
                    "error": "Too many requests. Please try again later.",
                    "data": {
                        "action": action_name,
                        "retry_after_seconds": retry_after,
                    }
                }, status=429)

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


def require_admin_jwt(view_func):
    """Decorator to enforce Admin JWT token."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        token = ""
        auth_header = request.headers.get("Authorization", "")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        else:
            token = request.GET.get("token", "")
            if not token:
                token = request.GET.get("jwt", "")
                
        if not token or token == "undefined" or token == "null":
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Authentication required"
            }, status=401)
            
        blocked, bl_resp = check_token_blacklist(token)
        if blocked:
            return bl_resp

        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
            if not payload.get("is_admin"):
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": "Admin access required"
                }, status=403)
            request.admin_email = payload.get("email")
            request.admin_role = payload.get("role", "super_admin")
        except JWTError:
            return JsonResponse({
                "success": False,
                "data": None,
                "error": "Invalid or expired token"
            }, status=401)
            
        return view_func(request, *args, **kwargs)
    return _wrapped_view


def require_admin_role(*allowed_roles):
    """Server-side RBAC decorator for Admin endpoints."""
    def decorator(view_func):
        @require_admin_jwt
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            role = getattr(request, 'admin_role', 'super_admin')
            # Normalize "admin" to "super_admin" for backwards compatibility
            normalized_role = "super_admin" if role in ["super_admin", "admin"] else role
            expanded_allowed = set(allowed_roles)
            if "super_admin" in expanded_allowed:
                expanded_allowed.add("admin")

            if role not in expanded_allowed and normalized_role not in expanded_allowed:
                return JsonResponse({
                    "success": False,
                    "data": None,
                    "error": f"Insufficient admin privileges. Requires role in: {allowed_roles}"
                }, status=403)
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator



