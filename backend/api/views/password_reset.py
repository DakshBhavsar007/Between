"""
Forgot Password / Reset Password — Shared logic for all portals
(Recruiter, Seeker, Developer)
"""
import os
import json
import secrets
import logging
from datetime import datetime, timedelta, timezone
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from passlib.context import CryptContext
from jose import jwt


from api.models import Company, JobSeekerAccount, DeveloperAccount
from api.decorators import JWT_SECRET, JWT_ALGORITHM, rate_limit_ip
from api.services.email_service import send_email, build_between_email_html, _esc, _clean_subject
from models.schemas import success_response, error_response

logger = logging.getLogger(__name__)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

RESET_TOKEN_EXPIRE_MINUTES = 30


def _make_reset_token(user_id, user_type):
    """Create a short-lived JWT for password reset."""
    payload = {
        "reset_id": str(user_id),
        "type": user_type,  # "recruiter", "seeker", "developer"
        "exp": datetime.utcnow() + timedelta(minutes=RESET_TOKEN_EXPIRE_MINUTES),
        "purpose": "password_reset",
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _verify_reset_token(token, expected_type):
    """Verify and decode a reset token. Returns user_id or None."""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        if payload.get("purpose") != "password_reset":
            return None
        if payload.get("type") != expected_type:
            return None
        return payload.get("reset_id")
    except Exception:
        return None


def _parse_json_object(request):
    """Parse request.body as a JSON object (dict). Returns (data, None) or (None, error_response)."""
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def forgot_password_recruiter(request):
    """POST /api/v1/auth/forgot-password — Recruiter portal"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_email = data.get("email", "")
        if not isinstance(raw_email, str):
            return JsonResponse(error_response("Email is required"), status=400)
        email = raw_email.strip().lower()
        if not email:
            return JsonResponse(error_response("Email is required"), status=400)

        company = Company.objects.filter(email=email).first()
        if company:
            token = _make_reset_token(company.id, "recruiter")
            frontend_url = os.getenv("FRONTEND_URL", "https://between.indevs.in")
            reset_link = f"{frontend_url}/reset-password?token={token}&type=recruiter"
            try:
                safe_company_name = _esc(company.name)
                html_body = build_between_email_html(
                    title="Reset Your Password",
                    subtitle=f"Recruiter Account: {safe_company_name}",
                    body_content_html=f"""
                    <p>Hi <strong>{safe_company_name}</strong>,</p>
                    <p>We received a request to reset your password for your Between Recruiter account. Click the button below to set a new password:</p>
                    <p style="font-size: 13px; color: #64748b;">This reset link expires in <strong>{RESET_TOKEN_EXPIRE_MINUTES} minutes</strong>. If you did not request this, you can safely ignore this email.</p>
                    """,
                    cta_text="Reset Password",
                    cta_url=reset_link,
                    badge_text="Account Security"
                )
                send_email(
                    to_email=email,
                    subject=_clean_subject("Reset Your Password — Between"),
                    html_body=html_body,
                    text_body=f"Hi {company.name},\n\nReset your password: {reset_link}\n\n— Between AI Platform"
                )
            except Exception as email_err:
                logger.warning("Failed to send reset email (%s)", type(email_err).__name__)

        # Always return success to prevent email enumeration
        return JsonResponse(success_response({
            "message": "If an account exists with that email, a reset link has been sent."
        }))
    except Exception as e:
        logger.error("Recruiter forgot-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def reset_password_recruiter(request):
    """POST /api/v1/auth/reset-password — Recruiter portal"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        token = data.get("token")
        new_password = data.get("new_password")
        if not token or not new_password:
            return JsonResponse(error_response("token and new_password are required"), status=400)
        if not isinstance(token, str) or not isinstance(new_password, str):
            return JsonResponse(error_response("token and new_password must be strings"), status=400)

        if len(new_password) < 6:
            return JsonResponse(error_response("Password must be at least 6 characters"), status=400)

        user_id = _verify_reset_token(token, "recruiter")
        if not user_id:
            return JsonResponse(error_response("Invalid or expired reset token"), status=400)

        company = Company.objects.filter(id=user_id).first()
        if not company:
            return JsonResponse(error_response("Account not found"), status=404)

        company.password_hash = pwd_context.hash(new_password[:72])
        company.save(update_fields=["password_hash"])

        return JsonResponse(success_response({"message": "Password reset successfully. You can now log in."}))
    except Exception as e:
        logger.error("Recruiter reset-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def forgot_password_seeker(request):
    """POST /api/v1/seeker/auth/forgot-password"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_email = data.get("email", "")
        if not isinstance(raw_email, str):
            return JsonResponse(error_response("Email is required"), status=400)
        email = raw_email.strip().lower()
        if not email:
            return JsonResponse(error_response("Email is required"), status=400)

        seeker = JobSeekerAccount.objects.filter(email=email, is_active=True).first()
        if seeker:
            token = _make_reset_token(seeker.id, "seeker")
            frontend_url = os.getenv("FRONTEND_URL", "https://between.indevs.in")
            reset_link = f"{frontend_url}/seeker/reset-password?token={token}&type=seeker"
            try:
                safe_seeker_name = _esc(seeker.full_name)
                html_body = build_between_email_html(
                    title="Reset Your Password",
                    subtitle=f"Seeker Account: {safe_seeker_name}",
                    body_content_html=f"""
                    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
                    <p>We received a request to reset your password for your Between Seeker account. Click the button below to set a new password:</p>
                    <p style="font-size: 13px; color: #64748b;">This reset link expires in <strong>{RESET_TOKEN_EXPIRE_MINUTES} minutes</strong>. If you did not request this, you can safely ignore this email.</p>
                    """,
                    cta_text="Reset Password",
                    cta_url=reset_link,
                    badge_text="Account Security"
                )
                send_email(
                    to_email=email,
                    subject=_clean_subject("Reset Your Password — Between"),
                    html_body=html_body,
                    text_body=f"Hi {seeker.full_name},\n\nReset your password: {reset_link}\n\n— Between AI Platform"
                )
            except Exception as email_err:
                logger.warning("Failed to send seeker reset email (%s)", type(email_err).__name__)

        return JsonResponse(success_response({
            "message": "If an account exists with that email, a reset link has been sent."
        }))
    except Exception as e:
        logger.error("Seeker forgot-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def reset_password_seeker(request):
    """POST /api/v1/seeker/auth/reset-password"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        token = data.get("token")
        new_password = data.get("new_password")
        if not token or not new_password:
            return JsonResponse(error_response("token and new_password are required"), status=400)
        if not isinstance(token, str) or not isinstance(new_password, str):
            return JsonResponse(error_response("token and new_password must be strings"), status=400)

        if len(new_password) < 6:
            return JsonResponse(error_response("Password must be at least 6 characters"), status=400)

        user_id = _verify_reset_token(token, "seeker")
        if not user_id:
            return JsonResponse(error_response("Invalid or expired reset token"), status=400)

        seeker = JobSeekerAccount.objects.filter(id=user_id, is_active=True).first()
        if not seeker:
            return JsonResponse(error_response("Account not found"), status=404)

        seeker.password_hash = pwd_context.hash(new_password[:72])
        seeker.save(update_fields=["password_hash"])

        return JsonResponse(success_response({"message": "Password reset successfully. You can now log in."}))
    except Exception as e:
        logger.error("Seeker reset-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def forgot_password_developer(request):
    """POST /api/developer/auth/forgot-password"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_email = data.get("email", "")
        if not isinstance(raw_email, str):
            return JsonResponse(error_response("Email is required"), status=400)
        email = raw_email.strip().lower()
        if not email:
            return JsonResponse(error_response("Email is required"), status=400)

        dev = DeveloperAccount.objects.filter(email=email, is_banned=False).first()
        if dev:
            token = _make_reset_token(dev.id, "developer")
            frontend_url = os.getenv("FRONTEND_URL", "https://between.indevs.in")
            reset_link = f"{frontend_url}/developer/reset-password?token={token}&type=developer"
            try:
                dev_display_name = dev.full_name or dev.company_name or "Developer"
                safe_dev_name = _esc(dev_display_name)
                html_body = build_between_email_html(
                    title="Reset Your Password",
                    subtitle=f"Developer Account: {safe_dev_name}",
                    body_content_html=f"""
                    <p>Hi <strong>{safe_dev_name}</strong>,</p>
                    <p>We received a request to reset your password for your Between Developer Portal account. Click the button below to set a new password:</p>
                    <p style="font-size: 13px; color: #64748b;">This reset link expires in <strong>{RESET_TOKEN_EXPIRE_MINUTES} minutes</strong>. If you did not request this, you can safely ignore this email.</p>
                    """,
                    cta_text="Reset Password",
                    cta_url=reset_link,
                    badge_text="Account Security"
                )
                send_email(
                    to_email=email,
                    subject=_clean_subject("Reset Your Password — Between Developer Portal"),
                    html_body=html_body,
                    text_body=f"Hi {dev_display_name},\n\nReset your password: {reset_link}\n\n— Between AI Platform"
                )
            except Exception as email_err:
                logger.warning("Failed to send developer reset email (%s)", type(email_err).__name__)

        return JsonResponse(success_response({
            "message": "If an account exists with that email, a reset link has been sent."
        }))
    except Exception as e:
        logger.error("Developer forgot-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(3, 3600, "password_reset")
def reset_password_developer(request):
    """POST /api/developer/auth/reset-password"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        token = data.get("token")
        new_password = data.get("new_password")
        if not token or not new_password:
            return JsonResponse(error_response("token and new_password are required"), status=400)
        if not isinstance(token, str) or not isinstance(new_password, str):
            return JsonResponse(error_response("token and new_password must be strings"), status=400)

        if len(new_password) < 6:
            return JsonResponse(error_response("Password must be at least 6 characters"), status=400)

        user_id = _verify_reset_token(token, "developer")
        if not user_id:
            return JsonResponse(error_response("Invalid or expired reset token"), status=400)

        dev = DeveloperAccount.objects.filter(id=user_id, is_banned=False).first()
        if not dev:
            return JsonResponse(error_response("Account not found"), status=404)

        dev.password_hash = pwd_context.hash(new_password[:72])
        dev.save(update_fields=["password_hash"])

        return JsonResponse(success_response({"message": "Password reset successfully. You can now log in."}))
    except Exception as e:
        logger.error("Developer reset-password failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
