import hmac
import json
import os
import secrets
import logging
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.core.cache import cache
from api.models import Company, JobSeekerAccount, DeveloperAccount
from api.services.email_service import send_email, _clean_subject
from api.decorators import rate_limit_ip

logger = logging.getLogger(__name__)

_SIGNUP_OTP_RESPONSE_MESSAGE = 'If this email is eligible, a verification code has been sent.'


_DISALLOWED_DEMO_ENVS = frozenset({"prod", "production", "staging", "stage"})


def _is_demo_otp_enabled() -> bool:
    """Allow simulated phone OTP only on explicit local development opt-in."""
    if not bool(getattr(settings, "DEBUG", False)):
        return False
    if os.getenv("ALLOW_DEMO_OTP", "false").strip().lower() != "true":
        return False
    for env_var in ("ENVIRONMENT", "DJANGO_ENV", "APP_ENV"):
        if os.getenv(env_var, "").strip().lower() in _DISALLOWED_DEMO_ENVS:
            return False
    if os.getenv("RENDER", "").strip().lower() in ("true", "1"):
        return False
    if os.getenv("RAILWAY_ENVIRONMENT", "").strip():
        return False
    return True


def _parse_json_body(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    return body

def get_user_by_role_and_email(role, email):
    if role == 'seeker':
        return JobSeekerAccount.objects.filter(email=email).first()
    elif role == 'recruiter':
        return Company.objects.filter(email=email).first()
    elif role == 'developer':
        return DeveloperAccount.objects.filter(email=email).first()
    return None

def get_user_by_role_and_phone(role, phone):
    if role == 'seeker':
        return JobSeekerAccount.objects.filter(phone=phone).first()
    elif role == 'developer':
        return DeveloperAccount.objects.filter(phone=phone).first()
    return None

def _build_otp_html(otp, purpose="email verification"):
    """Build a branded HTML email body for OTP delivery."""
    from api.services.email_service import build_between_email_html, _esc
    safe_purpose = _esc(purpose)
    safe_otp = _esc(otp)
    body_html = f"""
    <p>Please use the following 6-digit verification code to complete your <strong>{safe_purpose}</strong>:</p>
    
    <div style="background: #eff6ff; border: 1.5px dashed #bfdbfe; border-radius: 16px; padding: 24px; text-align: center; margin: 24px 0;">
        <div style="font-size: 38px; font-weight: 850; letter-spacing: 8px; color: #1e40af; font-family: 'SF Mono', 'Fira Code', 'Courier New', monospace; padding-left: 8px;">
            {safe_otp}
        </div>
    </div>
    
    <div style="background-color: #f8fafc; border-radius: 12px; padding: 16px; border: 1px solid #e2e8f0; margin-bottom: 12px;">
        <p style="color: #475569; font-size: 13px; margin: 0; line-height: 1.6; text-align: center;">
            This code is valid for <strong>5 minutes</strong>. If you did not request this code, you can safely ignore this email.
        </p>
    </div>
    """
    return build_between_email_html(
        title="Verification Code",
        subtitle=f"Use this 6-digit code for {safe_purpose}",
        body_content_html=body_html,
        badge_text="Security Verification"
    )


@csrf_exempt
@rate_limit_ip(5, 60, "otp_send")
def send_email_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)
    
    try:
        body = _parse_json_body(request)
        if body is None:
            return JsonResponse({'success': False, 'error': 'Invalid JSON body'}, status=400)

        raw_email = body.get('email')
        raw_role = body.get('role')  # 'seeker', 'recruiter', 'developer'
        is_signup = body.get('is_signup', False) is True

        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''
        role = raw_role.strip() if isinstance(raw_role, str) else ''

        if not email or not role:
            return JsonResponse({'success': False, 'error': 'Email and role are required'}, status=400)

        if role not in ('seeker', 'recruiter', 'developer'):
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)

        # If signup and email already exists, return the same response without sending or overwriting OTP.
        user = get_user_by_role_and_email(role, email)
        if is_signup and user:
            return JsonResponse({'success': True, 'data': {'message': _SIGNUP_OTP_RESPONSE_MESSAGE}})

        # Generate 6-digit OTP using CSPRNG
        otp = f"{secrets.randbelow(900000) + 100000:06d}"
        cache_key = f"otp:{role}:{email}"
        cache.set(cache_key, otp, timeout=300)  # 5 minutes expiration

        # Send Email
        subject = _clean_subject("Your Verification Code — Between AI")
        text_body = f"Your verification code is: {otp}. It will expire in 5 minutes."
        html_body = _build_otp_html(otp, purpose="email verification")

        try:
            sent = send_email(to_email=email, subject=subject, html_body=html_body, text_body=text_body)
        except Exception as e:
            cache.delete(cache_key)
            logger.error(
                "Email OTP delivery exception (role=%s, is_signup=%s, error=%s)",
                role,
                is_signup,
                type(e).__name__,
                exc_info=False,
            )
            if is_signup:
                return JsonResponse({'success': True, 'data': {'message': _SIGNUP_OTP_RESPONSE_MESSAGE}})
            return JsonResponse({'success': False, 'error': 'Failed to send verification email'}, status=500)

        if not sent:
            cache.delete(cache_key)
            logger.error("Email OTP delivery failed (role=%s, is_signup=%s)", role, is_signup)
            if is_signup:
                return JsonResponse({'success': True, 'data': {'message': _SIGNUP_OTP_RESPONSE_MESSAGE}})
            return JsonResponse({'success': False, 'error': 'Failed to send verification email'}, status=500)

        message = _SIGNUP_OTP_RESPONSE_MESSAGE if is_signup else 'Verification code sent successfully to your email.'
        return JsonResponse({'success': True, 'data': {'message': message}})

    except Exception as e:
        logger.error("Failed to send email OTP (%s)", type(e).__name__, exc_info=False)
        return JsonResponse({'success': False, 'error': 'An internal error occurred.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_verify")
def verify_email_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    try:
        body = _parse_json_body(request)
        if body is None:
            return JsonResponse({'success': False, 'error': 'Invalid JSON body'}, status=400)

        raw_email = body.get('email')
        raw_role = body.get('role')
        raw_otp = body.get('otp')

        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''
        role = raw_role.strip() if isinstance(raw_role, str) else ''
        otp_submitted = raw_otp.strip() if isinstance(raw_otp, str) else ''

        if not email or not role or not otp_submitted:
            return JsonResponse({'success': False, 'error': 'Email, role, and OTP are required'}, status=400)

        if role not in ('seeker', 'recruiter', 'developer'):
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)

        cache_key = f"otp:{role}:{email}"
        saved_otp = cache.get(cache_key)

        if not saved_otp:
            return JsonResponse({'success': False, 'error': 'Verification code has expired. Please request a new one.'}, status=400)

        if not hmac.compare_digest(str(saved_otp), otp_submitted):
            return JsonResponse({'success': False, 'error': 'Invalid verification code.'}, status=400)

        # Mark verified if user exists
        user = get_user_by_role_and_email(role, email)
        if user:
            if role in ('seeker', 'recruiter'):
                user.email_verified = True
            elif role == 'developer':
                user.is_verified = True  # Developer uses is_verified for email
            user.save()

        cache.delete(cache_key)

        return JsonResponse({
            'success': True,
            'data': {
                'message': 'Email verified successfully',
                'email_verified': True
            }
        })

    except Exception as e:
        logger.error("Failed to verify email OTP (%s)", type(e).__name__, exc_info=False)
        return JsonResponse({'success': False, 'error': 'An internal error occurred.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_send")
def send_phone_otp(request):
    """
    Send phone verification OTP.
    Attempts to send via 2Factor SMS/Voice if configured. In explicitly opted-in local
    development only (DEBUG=True and ALLOW_DEMO_OTP=true outside production), falls back
    to a simulated OTP without logging it; otherwise returns HTTP 503.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    try:
        body = _parse_json_body(request)
        if body is None:
            return JsonResponse({'success': False, 'error': 'Invalid JSON body'}, status=400)

        raw_phone = body.get('phone')
        raw_role = body.get('role')
        raw_email = body.get('email')  # Used to locate the user account if they exist
        method = body.get('method', 'sms')  # 'sms' or 'voice'
        if method not in ('sms', 'voice'):
            method = 'sms'

        phone = raw_phone.strip() if isinstance(raw_phone, str) else ''
        role = raw_role.strip() if isinstance(raw_role, str) else ''
        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''

        if not role:
            return JsonResponse({'success': False, 'error': 'Role is required'}, status=400)

        if role == 'recruiter':
            return JsonResponse({'success': False, 'error': 'Phone verification is not required for Company accounts.'}, status=400)

        if role not in ('seeker', 'developer'):
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)

        if not phone and not email:
            return JsonResponse({'success': False, 'error': 'Phone number or email is required'}, status=400)

        # Normalize phone first for consistent rate limiting and API calls
        normalized_phone = phone
        if normalized_phone and not normalized_phone.startswith("+"):
            normalized_phone = normalized_phone.lstrip("0")
            if len(normalized_phone) == 10:
                normalized_phone = "+91" + normalized_phone

        if not normalized_phone:
            return JsonResponse({'success': False, 'error': 'Invalid phone number format'}, status=400)

        from api.services.twofactor_service import send_otp

        # Rate Limiting: 1 request per phone number per 60 seconds
        cache_key_60s = f"phone_otp_limit_60s:{role}:{normalized_phone}"
        if cache.get(cache_key_60s):
            logger.warning("Phone OTP request rejected due to 60s rate limit (role=%s)", role)
            return JsonResponse({
                'success': False,
                'error': 'Please wait 60 seconds before requesting another verification code.'
            }, status=429)

        # Rate Limiting: 5 requests per phone number per 24 hours
        cache_key_daily = f"phone_otp_limit_daily:{role}:{normalized_phone}"
        daily_count = cache.get(cache_key_daily) or 0
        if daily_count >= 5:
            logger.warning("Phone OTP request rejected due to daily rate limit (role=%s)", role)
            return JsonResponse({
                'success': False,
                'error': 'Maximum daily limit of 5 OTP requests reached for this phone number.'
            }, status=429)

        # Look up user email if missing
        user_email = email
        if not user_email and phone:
            user = get_user_by_role_and_phone(role, phone)
            if user:
                user_email = user.email

        # Attempt to send via real 2Factor SMS/Voice
        sms_sent = False
        session_id = ""
        try:
            res = send_otp(phone_number=normalized_phone, method=method)
            if isinstance(res, dict) and res.get("success") and res.get("session_id"):
                sms_sent = True
                session_id = res.get("session_id")
            else:
                logger.warning("2Factor OTP send failed (role=%s, method=%s)", role, method)
        except Exception as e:
            logger.warning("2Factor OTP send exception (role=%s, method=%s, error=%s)", role, method, type(e).__name__, exc_info=False)

        if sms_sent:
            # Store session_id in cache against phone number (with a 5 minute timeout)
            session_cache_key = f"twofactor_session:{role}:{normalized_phone}"
            cache.set(session_cache_key, session_id, timeout=300)

            # Apply Rate Limits on successful dispatch
            cache.set(cache_key_60s, True, timeout=60)
            cache.set(cache_key_daily, daily_count + 1, timeout=86400)

            logger.info("2Factor OTP verification code dispatched (role=%s, method=%s)", role, method.upper())
            channel_name = "SMS" if method == "sms" else "Voice Call"
            return JsonResponse({
                'success': True,
                'data': {
                    'message': f'Verification code sent successfully via {channel_name}.',
                }
            })

        if not _is_demo_otp_enabled():
            logger.warning("Phone OTP unavailable; SMS dispatch failed and demo OTP is disabled (role=%s, method=%s)", role, method)
            return JsonResponse({
                'success': False,
                'error': 'SMS verification is temporarily unavailable. Please try again later.'
            }, status=503)

        # Explicitly opted-in local development fallback only (never log OTP or identifiers)
        otp = f"{secrets.randbelow(900000) + 100000:06d}"
        key_identifier = user_email or phone
        cache_key = f"phone_otp:{role}:{key_identifier}"
        cache.set(cache_key, otp, timeout=300)  # 5 minutes

        # Apply Rate Limits for simulated OTP as well
        cache.set(cache_key_60s, True, timeout=60)
        cache.set(cache_key_daily, daily_count + 1, timeout=86400)

        logger.info("Development-only simulated phone OTP generated (value suppressed, role=%s)", role)
        return JsonResponse({
            'success': True,
            'data': {
                'message': f'Simulated OTP sent to your phone. (Demo code: {otp})',
            }
        })

    except Exception as e:
        logger.error("Failed to send phone OTP (%s)", type(e).__name__, exc_info=False)
        return JsonResponse({'success': False, 'error': 'An internal error occurred.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_verify")
def verify_phone_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)

    try:
        body = _parse_json_body(request)
        if body is None:
            return JsonResponse({'success': False, 'error': 'Invalid JSON body'}, status=400)

        raw_phone = body.get('phone')
        raw_email = body.get('email')
        raw_role = body.get('role')
        raw_otp = body.get('otp')

        phone = raw_phone.strip() if isinstance(raw_phone, str) else ''
        email = raw_email.strip().lower() if isinstance(raw_email, str) else ''
        role = raw_role.strip() if isinstance(raw_role, str) else ''
        otp_submitted = raw_otp.strip() if isinstance(raw_otp, str) else ''

        if not role or not otp_submitted:
            return JsonResponse({'success': False, 'error': 'Role and OTP are required'}, status=400)
        if role == 'recruiter':
            return JsonResponse({'success': False, 'error': 'Phone verification is not required for Company accounts.'}, status=400)
        if role not in ('seeker', 'developer'):
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)
        if not phone and not email:
            return JsonResponse({'success': False, 'error': 'Phone or email is required'}, status=400)

        # Normalize phone
        normalized_phone = phone
        if normalized_phone and not normalized_phone.startswith("+"):
            normalized_phone = normalized_phone.lstrip("0")
            if len(normalized_phone) == 10:
                normalized_phone = "+91" + normalized_phone

        # Determine the cache key
        user_email = email
        if not user_email and phone:
            user = get_user_by_role_and_phone(role, phone)
            if user:
                user_email = user.email

        key_identifier = user_email or phone
        if not key_identifier:
            return JsonResponse({'success': False, 'error': 'Could not locate identifier for verification'}, status=400)

        # Attempt to verify via 2Factor API
        from api.services.twofactor_service import verify_otp

        session_cache_key = f"twofactor_session:{role}:{normalized_phone}"
        session_id = cache.get(session_cache_key)

        verified = False
        if session_id:
            try:
                res = verify_otp(session_id=session_id, otp_code=otp_submitted)
                if isinstance(res, dict) and res.get("success"):
                    verified = True
                    cache.delete(session_cache_key)
                    logger.info("2Factor OTP verification successful (role=%s)", role)
                else:
                    logger.warning("2Factor OTP verification failed (role=%s)", role)
                    return JsonResponse({'success': False, 'error': 'Invalid verification code.'}, status=400)
            except Exception as e:
                logger.warning("2Factor OTP verification check exception (role=%s, error=%s)", role, type(e).__name__, exc_info=False)

        # Development-only local memory cache check
        if not verified and not session_id and _is_demo_otp_enabled():
            cache_key = f"phone_otp:{role}:{key_identifier}"
            saved_otp = cache.get(cache_key)
            if saved_otp and hmac.compare_digest(str(saved_otp), otp_submitted):
                verified = True
                cache.delete(cache_key)
                logger.info("Development-only simulated OTP verification successful (role=%s)", role)

        if not verified:
            logger.warning("Invalid phone OTP verification attempt (role=%s)", role)
            return JsonResponse({'success': False, 'error': 'Invalid or expired verification code.'}, status=400)

        # Look up user and mark phone as verified IF they exist
        user = get_user_by_role_and_email(role, user_email) if user_email else None
        if not user and phone:
            user = get_user_by_role_and_phone(role, phone)

        if user:
            user.phone_verified = True
            if phone and hasattr(user, 'phone'):
                user.phone = phone
            user.save()

        return JsonResponse({
            'success': True,
            'data': {
                'message': 'Phone number verified successfully',
                'phone_verified': True
            }
        })

    except Exception as e:
        logger.error("Failed to verify phone OTP (%s)", type(e).__name__, exc_info=False)
        return JsonResponse({'success': False, 'error': 'An internal error occurred.'}, status=500)
