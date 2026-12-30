import hmac
import json
import secrets
import logging
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.core.cache import cache
from api.models import Company, JobSeekerAccount, DeveloperAccount
from api.services.email_service import send_email
from api import decorators as _decorators
from api.decorators import rate_limit_ip

logger = logging.getLogger(__name__)

_VALID_ROLES = ("seeker", "recruiter", "developer")
_EMAIL_PROOF_TTL_SECONDS = 900  # 15 minutes


def _decode_redis_val(val):
    if val is None:
        return None
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8")
    return str(val)


def _email_store_set(key, value, ttl_seconds):
    _decorators.redis_client.setex(key, ttl_seconds, value)


def _email_store_get(key):
    return _decode_redis_val(_decorators.redis_client.get(key))


def _email_store_delete(key):
    _decorators.redis_client.delete(key)


def _email_store_pop(key):
    rc = _decorators.redis_client
    if hasattr(rc, "getdel"):
        return _decode_redis_val(rc.getdel(key))
    val = _decode_redis_val(rc.get(key))
    if val is not None:
        rc.delete(key)
    return val


def _normalize_role_and_email(role, email):
    if not isinstance(role, str) or not isinstance(email, str):
        return "", ""
    return role.strip().lower(), email.strip().lower()


def consume_email_verification_proof(role, email, proof):
    """Validate and consume a single-use Redis-backed email verification proof."""
    norm_role, norm_email = _normalize_role_and_email(role, email)
    if norm_role not in _VALID_ROLES or not norm_email or not isinstance(proof, str):
        return False
    submitted = proof.strip()
    if not submitted:
        return False
    proof_key = f"email_verified_proof:{norm_role}:{norm_email}"
    try:
        expected = _email_store_get(proof_key)
        if not expected:
            return False
        if not hmac.compare_digest(expected.encode("utf-8"), submitted.encode("utf-8")):
            return False
        # Atomic pop when Redis supports GETDEL; re-check matched value to avoid consuming a newer proof.
        popped = _email_store_pop(proof_key)
        return bool(popped and hmac.compare_digest(popped.encode("utf-8"), submitted.encode("utf-8")))
    except Exception as exc:
        logger.error("Email verification proof store unavailable (%s)", type(exc).__name__)
        return False


def get_user_by_role_and_email(role, email):
    norm_role, norm_email = _normalize_role_and_email(role, email)
    if not norm_email:
        return None
    if norm_role == 'seeker':
        return JobSeekerAccount.objects.filter(email__iexact=norm_email).first()
    elif norm_role == 'recruiter':
        return Company.objects.filter(email__iexact=norm_email).first()
    elif norm_role == 'developer':
        return DeveloperAccount.objects.filter(email__iexact=norm_email).first()
    return None

def get_user_by_role_and_phone(role, phone):
    if role == 'seeker':
        return JobSeekerAccount.objects.filter(phone=phone).first()
    elif role == 'developer':
        return DeveloperAccount.objects.filter(phone=phone).first()
    return None

def _build_otp_html(otp, purpose="email verification"):
    """Build a branded HTML email body for OTP delivery."""
    from api.services.email_service import build_between_email_html
    body_html = f"""
    <p>Please use the following 6-digit verification code to complete your <strong>{purpose}</strong>:</p>
    
    <div style="background: #eff6ff; border: 1.5px dashed #bfdbfe; border-radius: 16px; padding: 24px; text-align: center; margin: 24px 0;">
        <div style="font-size: 38px; font-weight: 850; letter-spacing: 8px; color: #1e40af; font-family: 'SF Mono', 'Fira Code', 'Courier New', monospace; padding-left: 8px;">
            {otp}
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
        subtitle=f"Use this 6-digit code for {purpose}",
        body_content_html=body_html,
        badge_text="Security Verification"
    )


@csrf_exempt
@rate_limit_ip(5, 60, "otp_send")
def send_email_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)
    
    try:
        body = json.loads(request.body)
        email_raw = body.get('email')
        role_raw = body.get('role')  # 'seeker', 'recruiter', 'developer'
        is_signup = body.get('is_signup', False)
        role, email = _normalize_role_and_email(role_raw, email_raw)
        
        if not email or not role:
            return JsonResponse({'success': False, 'error': 'Email and role are required'}, status=400)
        if role not in _VALID_ROLES:
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)
        
        # If signup, ensure email is not already registered
        user = get_user_by_role_and_email(role, email)
        if is_signup and user:
            return JsonResponse({'success': False, 'error': 'An account with this email already exists'}, status=400)
        
        # Generate 6-digit OTP using CSPRNG and store in shared Redis (multi-worker safe)
        otp = str(secrets.randbelow(900000) + 100000)
        cache_key = f"otp:{role}:{email}"
        try:
            _email_store_set(cache_key, otp, 300)  # 5 minutes expiration
        except Exception as exc:
            logger.error("Email OTP store unavailable (%s)", type(exc).__name__)
            return JsonResponse({'success': False, 'error': 'Verification service temporarily unavailable.'}, status=503)
        
        # Send Email
        subject = "Your Verification Code — Between AI"
        text_body = f"Your verification code is: {otp}. It will expire in 5 minutes."
        html_body = _build_otp_html(otp, purpose="email verification")
        
        sent = send_email(to_email=email, subject=subject, html_body=html_body, text_body=text_body)
        if not sent:
            return JsonResponse({'success': False, 'error': 'Failed to send verification email'}, status=500)
            
        return JsonResponse({'success': True, 'data': {'message': 'Verification code sent successfully to your email.'}})
        
    except Exception as e:
        logger.error("Failed to send email OTP (%s)", type(e).__name__)
        return JsonResponse({'success': False, 'error': 'Unable to process verification request.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_verify")
def verify_email_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)
    
    try:
        body = json.loads(request.body)
        email_raw = body.get('email')
        role_raw = body.get('role')
        otp_submitted = body.get('otp')
        role, email = _normalize_role_and_email(role_raw, email_raw)
        
        if not email or not role or not otp_submitted or not isinstance(otp_submitted, str):
            return JsonResponse({'success': False, 'error': 'Email, role, and OTP are required'}, status=400)
        if role not in _VALID_ROLES:
            return JsonResponse({'success': False, 'error': 'Invalid role'}, status=400)
        
        cache_key = f"otp:{role}:{email}"
        try:
            saved_otp = _email_store_get(cache_key)
        except Exception as exc:
            logger.error("Email OTP store unavailable (%s)", type(exc).__name__)
            return JsonResponse({'success': False, 'error': 'Verification service temporarily unavailable.'}, status=503)
        
        if not saved_otp:
            return JsonResponse({'success': False, 'error': 'Verification code has expired. Please request a new one.'}, status=400)

        if not hmac.compare_digest(
            str(saved_otp).encode("utf-8"), otp_submitted.strip().encode("utf-8")
        ):
            return JsonResponse({'success': False, 'error': 'Invalid verification code.'}, status=400)

        # Mark verified if user exists; otherwise issue a single-use Redis-backed signup proof.
        user = get_user_by_role_and_email(role, email)
        response_data = {
            'message': 'Email verified successfully',
            'email_verified': True,
        }
        try:
            if user:
                if role in ('seeker', 'recruiter'):
                    user.email_verified = True
                    user.save(update_fields=['email_verified'])
                elif role == 'developer':
                    user.is_verified = True  # Developer uses is_verified for email
                    user.save(update_fields=['is_verified'])
            else:
                proof = secrets.token_urlsafe(32)
                _email_store_set(
                    f"email_verified_proof:{role}:{email}",
                    proof,
                    _EMAIL_PROOF_TTL_SECONDS,
                )
                response_data['verification_proof'] = proof
            _email_store_delete(cache_key)
        except Exception as exc:
            logger.error("Email verification proof save failed (%s)", type(exc).__name__)
            return JsonResponse({'success': False, 'error': 'Verification service temporarily unavailable.'}, status=503)
        
        return JsonResponse({
            'success': True, 
            'data': response_data,
        })
        
    except Exception as e:
        logger.error("Failed to verify email OTP (%s)", type(e).__name__)
        return JsonResponse({'success': False, 'error': 'Unable to process verification request.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_send")
def send_phone_otp(request):
    """
    Send phone verification OTP.
    Attempts to send via 2Factor SMS/Voice if configured. Falls back to simulated OTP on screen for free tier.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)
    
    try:
        body = json.loads(request.body)
        phone = body.get('phone')
        role = body.get('role')
        email = body.get('email')  # Used to locate the user account if they exist
        method = body.get('method', 'sms')  # 'sms' or 'voice'
        if method not in ('sms', 'voice'):
            method = 'sms'
        
        if not role:
            return JsonResponse({'success': False, 'error': 'Role is required'}, status=400)
        
        if role == 'recruiter':
            return JsonResponse({'success': False, 'error': 'Phone verification is not required for Company accounts.'}, status=400)

        if not phone and not email:
            return JsonResponse({'success': False, 'error': 'Phone number or email is required'}, status=400)

        # Normalize phone first for consistent rate limiting and API calls
        normalized_phone = phone.strip() if phone else ""
        if normalized_phone and not normalized_phone.startswith("+"):
            normalized_phone = normalized_phone.lstrip("0")
            if len(normalized_phone) == 10:
                normalized_phone = "+91" + normalized_phone

        if not normalized_phone:
            return JsonResponse({'success': False, 'error': 'Invalid phone number format'}, status=400)

        # Import 2Factor service functions and logging utilities
        from api.services.twofactor_service import send_otp, mask_phone
        masked = mask_phone(normalized_phone)

        # Rate Limiting: 1 request per phone number per 60 seconds
        cache_key_60s = f"phone_otp_limit_60s:{role}:{normalized_phone}"
        if cache.get(cache_key_60s):
            logger.warning("OTP request rejected due to 60s rate limit for phone: %s", masked)
            return JsonResponse({
                'success': False, 
                'error': 'Please wait 60 seconds before requesting another verification code.'
            }, status=429)

        # Rate Limiting: 5 requests per phone number per 24 hours
        cache_key_daily = f"phone_otp_limit_daily:{role}:{normalized_phone}"
        daily_count = cache.get(cache_key_daily) or 0
        if daily_count >= 5:
            logger.warning("OTP request rejected due to daily rate limit (5/day) for phone: %s", masked)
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
            if res.get("success"):
                sms_sent = True
                session_id = res.get("session_id")
            else:
                logger.warning("2Factor OTP send failed (role=%s, method=%s)", role, method)
        except Exception as e:
            logger.warning("2Factor OTP send exception (role=%s, method=%s, error=%s)", role, method, type(e).__name__)

        if sms_sent:
            # Store session_id in cache against phone number (with a 5 minute timeout)
            session_cache_key = f"twofactor_session:{role}:{normalized_phone}"
            cache.set(session_cache_key, session_id, timeout=300)

            # Apply Rate Limits on successful dispatch
            cache.set(cache_key_60s, True, timeout=60)
            cache.set(cache_key_daily, daily_count + 1, timeout=86400)

            logger.info("2Factor OTP verification code dispatched (role=%s, method=%s)", role, method)
            channel_name = "SMS" if method == "sms" else "Voice Call"
            return JsonResponse({
                'success': True,
                'data': {
                    'message': f'Verification code sent successfully via {channel_name}.',
                }
            })

        # Fail closed: never expose simulated/demo OTP codes on SMS failure.
        logger.warning("Phone OTP unavailable; SMS dispatch failed (role=%s, method=%s)", role, method)
        return JsonResponse({
            'success': False,
            'error': 'SMS verification service is temporarily unavailable. Please try again later.'
        }, status=503)

    except Exception as e:
        logger.error("Failed to send phone OTP (%s)", type(e).__name__)
        return JsonResponse({'success': False, 'error': 'Unable to process verification request.'}, status=500)

@csrf_exempt
@rate_limit_ip(5, 60, "otp_verify")
def verify_phone_otp(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Method not allowed'}, status=405)
    
    try:
        body = json.loads(request.body)
        phone = body.get('phone')
        email = body.get('email')
        role = body.get('role')
        otp_submitted = body.get('otp')
        
        if not role or not otp_submitted:
            return JsonResponse({'success': False, 'error': 'Role and OTP are required'}, status=400)
        if role == 'recruiter':
            return JsonResponse({'success': False, 'error': 'Phone verification is not required for Company accounts.'}, status=400)
        if not phone and not email:
            return JsonResponse({'success': False, 'error': 'Phone or email is required'}, status=400)
        
        # Normalize phone
        normalized_phone = phone.strip() if phone else ""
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
        from api.services.twofactor_service import verify_otp, mask_phone
        masked = mask_phone(normalized_phone)
        
        session_cache_key = f"twofactor_session:{role}:{normalized_phone}"
        session_id = cache.get(session_cache_key)

        verified = False
        if session_id:
            try:
                res = verify_otp(session_id=session_id, otp_code=otp_submitted)
                if res.get("success"):
                    verified = True
                    cache.delete(session_cache_key)
                    logger.info("2Factor OTP verification successful (role=%s)", role)
                else:
                    logger.warning("2Factor OTP verification failed (role=%s)", role)
                    return JsonResponse({'success': False, 'error': 'Invalid verification code.'}, status=400)
            except Exception as e:
                logger.warning("2Factor OTP verification exception (role=%s, error=%s)", role, type(e).__name__)
                return JsonResponse({'success': False, 'error': 'Verification service unavailable.'}, status=503)

        # Fallback disabled: fail closed when no active 2Factor session exists.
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
        logger.error("Failed to verify phone OTP (%s)", type(e).__name__)
        return JsonResponse({'success': False, 'error': 'Unable to process verification request.'}, status=500)
