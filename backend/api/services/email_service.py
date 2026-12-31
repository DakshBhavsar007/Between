"""
Email Service
─────────────
High-quality, responsive HTML email service for Between AI platform.
Uses the SMTP configuration defined in Django settings / environment variables.
Supports HTML email templates with Between logo, clean design tokens, and strict NO-EMOJI rules.
All email & notification functions deliver full comprehensive details appropriate to their audience (candidate-facing emails omit AI match scores and unconfirmed automated shortlist/rejection claims).
"""

import html
import os
import logging
from urllib.parse import quote, urlparse
from django.core.mail import EmailMultiAlternatives, get_connection
from django.conf import settings
import httpx
from api.services.zeptomail_backend import mask_email, sanitize_error_text

logger = logging.getLogger(__name__)

# Sender address — kept for backward compatibility; send_email() resolves dynamically from settings.
DEFAULT_FALLBACK_FROM_EMAIL = "Between AI <support@between.indevs.in>"
FROM_EMAIL = getattr(settings, "DEFAULT_FROM_EMAIL", DEFAULT_FALLBACK_FROM_EMAIL)
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://between.indevs.in")


def _get_from_email() -> str:
    """Resolve the active sender dynamically from Django settings."""
    configured = getattr(settings, "DEFAULT_FROM_EMAIL", None)
    if configured and str(configured).strip():
        return str(configured).strip()
    return DEFAULT_FALLBACK_FROM_EMAIL


def _esc(value) -> str:
    """HTML-escape untrusted values for safe interpolation into HTML email templates."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _clean_subject(value: str) -> str:
    """Strip CR/LF characters from email subjects to prevent header injection."""
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def _get_trusted_origins() -> set:
    """
    Collect normalized (scheme, netloc) pairs strictly from existing app configuration:
    email_service.FRONTEND_URL, settings.FRONTEND_URL (if set), and settings.CORS_ALLOWED_ORIGINS.
    """
    candidates = [FRONTEND_URL, getattr(settings, "FRONTEND_URL", None)]
    cors_origins = getattr(settings, "CORS_ALLOWED_ORIGINS", ()) or ()
    if isinstance(cors_origins, (list, tuple, set)):
        candidates.extend(cors_origins)

    trusted = set()
    for raw_origin in candidates:
        origin = str(raw_origin or "").strip()
        if not origin or any(ord(ch) < 32 or ord(ch) == 127 for ch in origin):
            continue
        try:
            parsed = urlparse(origin)
            hostname = parsed.hostname
            _ = parsed.port
        except ValueError:
            continue
        scheme = parsed.scheme.lower()
        if (
            scheme in ("http", "https")
            and parsed.netloc
            and hostname
            and parsed.username is None
            and parsed.password is None
            and "@" not in parsed.netloc
            and "\\" not in parsed.netloc
            and not any(ch.isspace() for ch in parsed.netloc)
        ):
            trusted.add((scheme, parsed.netloc.lower()))
    return trusted


def _safe_http_url(raw_url: str, fallback: str = "", require_trusted_origin: bool = False) -> str:
    """
    Allow only absolute http:// or https:// URLs for email links.
    Relative paths (starting with a single '/' and not '//') are resolved against FRONTEND_URL.
    Rejects javascript:, data:, vbscript:, (multi-)entity-encoded unsafe schemes,
    protocol-relative '//', '/\\', backslashes, embedded userinfo, control characters,
    and malformed URLs. When require_trusted_origin=True, the URL origin (scheme, netloc)
    must also match _get_trusted_origins().
    """
    candidate = str(raw_url or "").strip()
    if not candidate:
        return fallback
    if "\\" in candidate or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return fallback
    if candidate.startswith("/\\"):
        return fallback
    if candidate.startswith("/") and not candidate.startswith("//"):
        base = (FRONTEND_URL or "").rstrip("/")
        candidate = f"{base}{candidate}" if base else ""
        if not candidate or "\\" in candidate or any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
            return fallback

    unescaped = candidate
    for _ in range(3):
        nxt = html.unescape(unescaped)
        if nxt == unescaped:
            break
        unescaped = nxt
    if html.unescape(unescaped) != unescaped:
        return fallback
    unescaped = unescaped.strip()
    if not unescaped or "\\" in unescaped or any(ord(ch) < 32 or ord(ch) == 127 for ch in unescaped):
        return fallback
    if unescaped.startswith("//") or unescaped.startswith("/\\"):
        return fallback

    try:
        parsed = urlparse(candidate)
        parsed_unescaped = urlparse(unescaped)
        hostname = parsed.hostname
        unescaped_hostname = parsed_unescaped.hostname
        _ = parsed.port
        _ = parsed_unescaped.port
    except ValueError:
        return fallback
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc or not hostname:
        return fallback
    if (
        parsed_unescaped.scheme.lower() != scheme
        or parsed_unescaped.netloc.lower() != parsed.netloc.lower()
        or not unescaped_hostname
    ):
        return fallback
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or "\\" in parsed.netloc
        or any(ch.isspace() for ch in parsed.netloc)
    ):
        return fallback
    if (
        parsed_unescaped.username is not None
        or parsed_unescaped.password is not None
        or "@" in parsed_unescaped.netloc
        or "\\" in parsed_unescaped.netloc
        or any(ch.isspace() for ch in parsed_unescaped.netloc)
    ):
        return fallback
    if require_trusted_origin and (scheme, parsed.netloc.lower()) not in _get_trusted_origins():
        return fallback
    return candidate


def _validate_rendered_cta_url(cta_url: str) -> str:
    """
    Validate a URL passed directly into build_between_email_html without double-escaping.
    Preserves already-escaped query strings (e.g. '&amp;' from recruitment_email_service.py),
    while dropping non-http(s), (multi-)entity-encoded unsafe schemes, embedded credentials,
    backslashes, protocol-relative URLs, malformed URLs, quotes, angle brackets, or control chars.
    """
    raw = str(cta_url or "").strip()
    if not raw:
        return ""
    if raw.startswith("//") or raw.startswith("/\\"):
        return ""
    if any(ch in raw for ch in ('"', "'", "<", ">", "\\")) or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in raw
    ):
        return ""

    unescaped = raw
    for _ in range(3):
        nxt = html.unescape(unescaped)
        if nxt == unescaped:
            break
        unescaped = nxt
    if html.unescape(unescaped) != unescaped:
        return ""

    unescaped = unescaped.strip()
    if not unescaped or unescaped.startswith("//") or unescaped.startswith("/\\"):
        return ""
    if "\\" in unescaped or any(ord(ch) < 32 or ord(ch) == 127 for ch in unescaped):
        return ""

    try:
        parsed_raw = urlparse(raw)
        parsed = urlparse(unescaped)
        raw_hostname = parsed_raw.hostname
        hostname = parsed.hostname
        _ = parsed_raw.port
        _ = parsed.port
    except ValueError:
        return ""

    if parsed_raw.scheme.lower() not in ("http", "https") or not parsed_raw.netloc or not raw_hostname:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or not hostname:
        return ""
    if (
        parsed_raw.username is not None
        or parsed_raw.password is not None
        or "@" in parsed_raw.netloc
        or "\\" in parsed_raw.netloc
        or any(ch.isspace() for ch in parsed_raw.netloc)
    ):
        return ""
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or "\\" in parsed.netloc
        or any(ch.isspace() for ch in parsed.netloc)
    ):
        return ""
    if (
        parsed_raw.scheme.lower() != parsed.scheme.lower()
        or parsed_raw.netloc.lower() != parsed.netloc.lower()
    ):
        return ""
    return raw


def build_between_email_html(
    title: str,
    subtitle: str = "",
    body_content_html: str = "",
    cta_text: str = None,
    cta_url: str = None,
    badge_text: str = None
) -> str:
    """
    Renders an ultra-premium, responsive, HTML email template for Between AI.
    - Features Between branding with styled SVG logo & header.
    - Strict NO EMOJI policy — clean SVG/CSS badges & Lucide-inspired design system.
    - Tailored color palette matching light & dark theme design system.
    - Note: Callers are responsible for HTML-escaping title, subtitle, badge_text,
      cta_text, and body_content_html (so pre-escaped callers like recruitment_email_service
      are not double-escaped). cta_url is scheme-validated (http/https only).
    """
    badge_html = ""
    if badge_text:
        badge_html = f"""
        <div style="display: inline-block; background: rgba(37, 99, 235, 0.1); border: 1px solid rgba(37, 99, 235, 0.25); border-radius: 20px; padding: 4px 14px; margin-bottom: 14px;">
            <span style="font-size: 11px; font-weight: 700; color: #2563eb; text-transform: uppercase; letter-spacing: 0.8px;">{badge_text}</span>
        </div>
        """

    cta_html = ""
    safe_cta_url = _validate_rendered_cta_url(cta_url) if cta_url else ""
    if cta_text and safe_cta_url:
        cta_html = f"""
        <div style="text-align: center; margin: 32px 0 20px;">
            <a href="{safe_cta_url}" target="_blank" style="display: inline-block; background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%); color: #ffffff; text-decoration: none; padding: 14px 34px; border-radius: 12px; font-size: 14px; font-weight: 700; letter-spacing: -0.2px; box-shadow: 0 4px 14px rgba(37, 99, 235, 0.35);">
                {cta_text}
            </a>
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f8fafc; font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased;">
    <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" style="background-color: #f8fafc; padding: 40px 16px;">
        <tr>
            <td align="center">
                <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0" style="max-width: 560px; background-color: #ffffff; border-radius: 20px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.05);">
                    
                    <!-- Header Bar -->
                    <tr>
                        <td style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); padding: 32px 32px 28px; text-align: left;">
                            <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
                                <tr>
                                    <td style="vertical-align: middle;">
                                        <table role="presentation" border="0" cellspacing="0" cellpadding="0">
                                            <tr>
                                                <td style="vertical-align: middle; padding-right: 12px;">
                                                    <div style="width: 32px; height: 32px; border-radius: 8px; background: #0f172a; padding: 3px; display: inline-block; box-sizing: border-box; vertical-align: middle;">
                                                        <svg viewBox="0 0 100 100" width="26" height="26" fill="none" xmlns="http://www.w3.org/2000/svg">
                                                            <defs>
                                                                <linearGradient id="logo-grad-email" x1="0%" y1="100%" x2="100%" y2="0%">
                                                                    <stop offset="0%" stop-color="#38bdf8" />
                                                                    <stop offset="100%" stop-color="#2563eb" />
                                                                </linearGradient>
                                                            </defs>
                                                            <line x1="32" y1="68" x2="68" y2="32" stroke="url(#logo-grad-email)" stroke-width="14" stroke-linecap="round" />
                                                            <circle cx="32" cy="68" r="16" fill="#38bdf8" />
                                                            <circle cx="68" cy="32" r="24" fill="#2563eb" />
                                                        </svg>
                                                    </div>
                                                </td>
                                                <td style="vertical-align: middle;">
                                                    <span style="font-size: 22px; font-weight: 900; color: #ffffff; letter-spacing: -0.5px; font-family: 'Inter', sans-serif;">Between</span>
                                                </td>
                                            </tr>
                                        </table>
                                    </td>
                                    <td align="right" style="vertical-align: middle;">
                                        <span style="font-size: 11px; font-weight: 700; color: #94a3b8; letter-spacing: 0.5px; text-transform: uppercase;">Recruitment AI</span>
                                    </td>
                                </tr>
                            </table>
                            <div style="margin-top: 24px;">
                                {badge_html}
                                <h1 style="color: #ffffff; font-size: 22px; font-weight: 800; margin: 0 0 6px; letter-spacing: -0.4px; line-height: 1.3;">{title}</h1>
                                {f'<p style="color: #94a3b8; font-size: 13px; margin: 0; line-height: 1.5;">{subtitle}</p>' if subtitle else ''}
                            </div>
                        </td>
                    </tr>

                    <!-- Body Content -->
                    <tr>
                        <td style="padding: 32px 32px 28px; background-color: #ffffff;">
                            <div style="color: #334155; font-size: 14px; line-height: 1.65;">
                                {body_content_html}
                            </div>
                            {cta_html}
                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style="background-color: #f8fafc; padding: 24px 32px; border-top: 1px solid #f1f5f9; text-align: center;">
                            <p style="color: #64748b; font-size: 12px; margin: 0 0 6px; font-weight: 500;">
                                Between Technologies Private Limited &bull; AI Recruitment Intelligence Platform
                            </p>
                            <p style="color: #94a3b8; font-size: 11px; margin: 0 0 12px;">
                                Need assistance? Contact our support desk at <a href="mailto:support@between.indevs.in" style="color: #2563eb; text-decoration: none; font-weight: 600;">support@between.indevs.in</a>
                            </p>
                            <p style="color: #cbd5e1; font-size: 11px; margin: 0;">
                                &copy; 2026 Between AI. All rights reserved.
                            </p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""


def _sanitize_email_metadata(value: str, secrets_to_redact: tuple) -> str:
    """Redact configured provider API keys, auth headers, query tokens, and email local parts."""
    cleaned = str(value or "")
    for secret in secrets_to_redact:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return sanitize_error_text(cleaned)


def send_email_with_metadata(
    to_email: str,
    subject: str,
    html_body: str = "",
    text_body: str = None,
) -> dict:
    """
    Core helper — sends email with HTML & plain text support via active Django EMAIL_BACKEND
    and returns structured delivery metadata:
      {"ok": bool, "outcome": "sent"|"failed"|"unknown", "provider": str,
       "provider_request_id": str, "error": str}
    """
    recipient_hint = mask_email(to_email)
    provider = (getattr(settings, "EMAIL_PROVIDER", "brevo") or "brevo").strip().lower()
    zoho_key = getattr(settings, "ZOHO_CPAAS_API_KEY", "") or ""
    anymail_cfg = getattr(settings, "ANYMAIL", None)
    brevo_key = (anymail_cfg.get("BREVO_API_KEY") if isinstance(anymail_cfg, dict) else "") or ""
    provider_secrets = tuple(k for k in (zoho_key, brevo_key) if k)
    connection = None

    try:
        connection = get_connection(fail_silently=False)
        msg = EmailMultiAlternatives(
            subject=subject.strip(),
            body=text_body or "Please view this email in an HTML-capable email client.",
            from_email=_get_from_email(),
            to=[to_email.strip()],
            connection=connection,
        )
        if html_body:
            msg.attach_alternative(html_body, "text/html")
        sent_count = msg.send(fail_silently=False)

        provider_request_id = ""
        outcome = "sent"
        error = ""
        results = getattr(connection, "last_results", None)
        if isinstance(results, list) and results and isinstance(results[-1], dict):
            last = results[-1]
            raw_req_id = last.get("provider_request_id") or ""
            provider_request_id = _sanitize_email_metadata(raw_req_id, provider_secrets)[:128]
            raw_outcome = last.get("outcome")
            if raw_outcome in ("sent", "failed", "unknown"):
                outcome = raw_outcome
            raw_err = last.get("error") or ""
            if raw_err:
                error = _sanitize_email_metadata(raw_err, provider_secrets)[:255]

        if not provider_request_id:
            anymail_status = getattr(msg, "anymail_status", None)
            msg_id = getattr(anymail_status, "message_id", None) if anymail_status else None
            if msg_id:
                provider_request_id = _sanitize_email_metadata(msg_id, provider_secrets)[:128]

        if sent_count and sent_count > 0 and outcome == "sent":
            logger.info("Email successfully dispatched to %s", recipient_hint)
            return {
                "ok": True,
                "outcome": "sent",
                "provider": provider,
                "provider_request_id": provider_request_id,
                "error": "",
            }

        final_outcome = outcome if outcome in ("failed", "unknown") else "failed"
        safe_err = error or "Email backend reported zero messages sent"
        logger.warning(
            "Email send failed to %s (outcome=%s)",
            recipient_hint,
            final_outcome,
        )
        return {
            "ok": False,
            "outcome": final_outcome,
            "provider": provider,
            "provider_request_id": provider_request_id,
            "error": safe_err,
        }
    except Exception as exc:
        safe_err = _sanitize_email_metadata(str(exc), provider_secrets)[:255]
        outcome = ""
        provider_request_id = ""

        if connection is not None:
            results = getattr(connection, "last_results", None)
            if isinstance(results, list) and results and isinstance(results[-1], dict):
                last = results[-1]
                raw_outcome = last.get("outcome")
                if raw_outcome in ("failed", "unknown"):
                    outcome = raw_outcome
                raw_req_id = last.get("provider_request_id") or ""
                provider_request_id = _sanitize_email_metadata(raw_req_id, provider_secrets)[:128]

        if outcome not in ("failed", "unknown"):
            exc_outcome = getattr(exc, "outcome", None)
            if exc_outcome in ("failed", "unknown"):
                outcome = exc_outcome
            elif isinstance(exc, httpx.TimeoutException) and not isinstance(
                exc, (httpx.ConnectTimeout, httpx.PoolTimeout)
            ):
                outcome = "unknown"
            else:
                outcome = "failed"

        if not provider_request_id:
            exc_req_id = getattr(exc, "provider_request_id", None)
            if exc_req_id:
                provider_request_id = _sanitize_email_metadata(exc_req_id, provider_secrets)[:128]

        logger.warning(
            "Email send failed to %s (%s, outcome=%s)",
            recipient_hint,
            type(exc).__name__,
            outcome,
        )
        return {
            "ok": False,
            "outcome": outcome,
            "provider": provider,
            "provider_request_id": provider_request_id,
            "error": safe_err,
        }


def send_email(to_email: str, subject: str, html_body: str = "", text_body: str = "") -> bool:
    """
    Core helper — sends email with HTML & plain text support via active Django EMAIL_BACKEND.
    """
    return bool(
        send_email_with_metadata(
            to_email=to_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
        )["ok"]
    )


def _send(to_email: str, subject: str, message: str) -> bool:
    """Internal fallback helper."""
    return send_email(to_email=to_email, subject=subject, text_body=message)


def send_application_received_to_company(
    company_email: str,
    company_name: str,
    seeker_name: str,
    job_title: str,
    session_id: str,
    match_score: str = None,
) -> bool:
    """
    Notify a company recruiter that a new candidate application has been submitted with full details.
    """
    subject = _clean_subject(f"New Candidate Application — {job_title}")
    title = "New Candidate Application"
    safe_company_name = _esc(company_name)
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    subtitle = f"Position: {safe_job_title}"
    badge = "New Application"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/dashboard/sessions/{quote(str(session_id), safe='')}")

    match_score_display = f"{int(match_score)}%" if (isinstance(match_score, (int, float)) and match_score > 0) else (str(match_score) if match_score else "N/A")
    safe_match_score_display = _esc(match_score_display)

    body_html = f"""
    <p>Hi <strong>{safe_company_name}</strong>,</p>
    <p>You have received a new application for the <strong>{safe_job_title}</strong> position on Between.</p>
    
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Applicant Name</p>
                    <p style="margin: 0; font-size: 16px; font-weight: 800; color: #0f172a;">{safe_seeker_name}</p>
                </td>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Match Score</p>
                    <p style="margin: 0; font-size: 16px; font-weight: 800; color: #059669;">{safe_match_score_display}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Target Job Role</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #2563eb;">{safe_job_title}</p>
                </td>
            </tr>
        </table>
    </div>
    
    <p>Log in to your Between Recruiter Dashboard to review the complete profile, ATS compatibility match details, and candidate resume.</p>
    """

    text_body = f"Hi {company_name},\n\nYou have received a new application from {seeker_name} for {job_title} ({match_score_display} Match).\n\nReview application: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Review Application",
        cta_url=_esc(cta_url),
        badge_text=badge
    )

    return send_email(to_email=company_email, subject=subject, html_body=html_email, text_body=text_body)


def send_application_confirmation_to_seeker(
    seeker_email: str,
    seeker_name: str,
    job_title: str,
    company_name: str,
    match_score: str = None,
    location: str = None,
) -> bool:
    """
    Confirm to a job seeker that their application was received and is pending recruiter review.
    `match_score` is retained strictly for signature backward compatibility and is never rendered.
    """
    _ = match_score  # Intentionally omitted from candidate-facing communications.
    subject = _clean_subject(f"Application Submitted — {job_title} at {company_name}")
    title = "Application Submitted"
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    safe_company_name = _esc(company_name)
    subtitle = f"{safe_job_title} at {safe_company_name}"
    badge = "Application Received"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/jobs/applications")

    location_display = str(location) if location else "Not specified"
    safe_location_display = _esc(location_display)

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>Your application for <strong>{safe_job_title}</strong> at <strong>{safe_company_name}</strong> has been received and is pending review by the hiring team.</p>
    
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Role</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 800; color: #0f172a;">{safe_job_title}</p>
                </td>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Company</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 700; color: #2563eb;">{safe_company_name}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Location</p>
                    <p style="margin: 0; font-size: 13px; font-weight: 600; color: #475569;">{safe_location_display}</p>
                </td>
            </tr>
        </table>
    </div>
    
    <p>You can track application stage updates, scheduled assessment rounds, and messages from the hiring team anytime on your Seeker Dashboard.</p>
    """

    text_body = f"Hi {seeker_name},\n\nYour application for {job_title} at {company_name} has been received and is pending review by the hiring team.\nLocation: {location_display}\n\nTrack applications: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Track Applications",
        cta_url=_esc(cta_url),
        badge_text=badge
    )

    email_sent = send_email(to_email=seeker_email, subject=subject, html_body=html_email, text_body=text_body)


    return email_sent


def send_status_update_to_seeker(
    seeker_email: str,
    seeker_name: str,
    job_title: str,
    company_name: str,
    new_status: str,
    match_score: str = None,
    current_round_name: str = None,
    previous_round_name: str = None,
    location: str = None,
    test_link: str = None,
    rejection_reason: str = None,
) -> bool:
    """
    Notify a job seeker about a recruiter-authorized application status update.
    `match_score` is retained strictly for signature backward compatibility and is never rendered.
    """
    _ = match_score  # Intentionally omitted from candidate-facing communications.
    raw_status = str(new_status or "").strip()
    status_key = raw_status.lower()
    status_display = raw_status.title() if raw_status else "Updated"

    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    safe_company_name = _esc(company_name)
    safe_status_display = _esc(status_display)
    safe_current_round = _esc(current_round_name) if current_round_name else ""
    safe_previous_round = _esc(previous_round_name) if previous_round_name else ""
    safe_location = _esc(location) if location else ""
    safe_rejection_reason = _esc(rejection_reason) if rejection_reason else ""

    if status_key == "shortlisted" and previous_round_name and current_round_name:
        status_body_html = (
            f"The hiring team has reviewed your application for <strong>{safe_job_title}</strong> at "
            f"<strong>{safe_company_name}</strong>, shortlisted you from <strong>{safe_previous_round}</strong>, "
            f"and advanced you to the next stage of recruitment: <strong>{safe_current_round}</strong>."
        )
        status_body_text = (
            f"The hiring team has reviewed your application for {job_title} at {company_name}, "
            f"shortlisted you from {previous_round_name}, and advanced you to the next stage of recruitment: "
            f"{current_round_name}."
        )
    elif status_key == "shortlisted":
        status_body_html = (
            f"The hiring team at <strong>{safe_company_name}</strong> has reviewed your application for "
            f"<strong>{safe_job_title}</strong> and shortlisted you to move forward to the next stage of recruitment."
        )
        status_body_text = (
            f"The hiring team at {company_name} has reviewed your application for {job_title} "
            f"and shortlisted you to move forward to the next stage of recruitment."
        )
    elif status_key == "rejected":
        status_body_html = (
            f"Thank you for applying for <strong>{safe_job_title}</strong> at <strong>{safe_company_name}</strong>. "
            f"After careful review of your qualifications, the hiring team has decided to move forward with other "
            f"candidates for this specific opening."
        )
        status_body_text = (
            f"Thank you for applying for {job_title} at {company_name}. After careful review of your "
            f"qualifications, the hiring team has decided to move forward with other candidates for this specific opening."
        )
    elif status_key == "hired":
        status_body_html = (
            f"Congratulations! The hiring team has extended an official employment offer to you for "
            f"<strong>{safe_job_title}</strong> at <strong>{safe_company_name}</strong>. Please log in to your "
            f"dashboard for onboarding details."
        )
        status_body_text = (
            f"Congratulations! The hiring team has extended an official employment offer to you for "
            f"{job_title} at {company_name}. Please log in to your dashboard for onboarding details."
        )
    else:
        status_body_html = (
            f"The hiring team has updated your application status for <strong>{safe_job_title}</strong> at "
            f"<strong>{safe_company_name}</strong> to: <strong>{safe_status_display}</strong>."
        )
        status_body_text = (
            f"The hiring team has updated your application status for {job_title} at {company_name} "
            f"to: {status_display}."
        )

    status_titles_html = {
        "shortlisted": f"Application Shortlisted: Advanced to {safe_current_round}" if current_round_name else "Application Shortlisted",
        "rejected":    "Application Status Update",
        "hired":       "Offer Extended",
    }
    status_titles_text = {
        "shortlisted": f"Application Shortlisted: Advanced to {current_round_name}" if current_round_name else "Application Shortlisted",
        "rejected":    "Application Status Update",
        "hired":       "Offer Extended",
    }

    status_badges = {
        "shortlisted": "Shortlisted Candidate",
        "rejected":    "Application Update",
        "hired":       "Offer Extended",
    }

    title_html = status_titles_html.get(status_key, "Application Status Update")
    title_text = status_titles_text.get(status_key, "Application Status Update")
    badge = status_badges.get(status_key, "Status Update")
    
    if status_key == "shortlisted" and previous_round_name and current_round_name:
        subject = _clean_subject(
            f"Application Shortlisted on {previous_round_name} — Advanced to {current_round_name} for {job_title}"
        )
    else:
        subject = _clean_subject(f"{title_text} — {job_title} at {company_name}")
    
    # Target CTA URL and text (allow only trusted http/https URLs or relative paths on FRONTEND_URL)
    default_apps_url = _safe_http_url(f"{FRONTEND_URL}/jobs/applications")
    safe_test_link = _safe_http_url(test_link, fallback="", require_trusted_origin=True)
    if safe_test_link:
        cta_url = safe_test_link
        cta_text = "Take Assessment / Test Now"
    else:
        cta_url = default_apps_url
        cta_text = "View Application Details"

    prev_round_html = f"""
    <tr>
        <td style="padding-bottom: 12px;" colspan="2">
            <p style="margin: 0 0 2px; font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Previous Stage Cleared</p>
            <p style="margin: 0; font-size: 14px; font-weight: 700; color: #15803d;">{safe_previous_round}</p>
        </td>
    </tr>
    """ if previous_round_name else ""

    round_html = f"""
    <tr>
        <td style="padding-bottom: 12px;" colspan="2">
            <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Current Active Stage</p>
            <p style="margin: 0; font-size: 14px; font-weight: 700; color: #2563eb;">{safe_current_round}</p>
        </td>
    </tr>
    """ if current_round_name else ""

    location_html = f"""
    <tr>
        <td style="padding-bottom: 12px;" colspan="2">
            <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Location & Work Mode</p>
            <p style="margin: 0; font-size: 13px; font-weight: 600; color: #475569;">{safe_location}</p>
        </td>
    </tr>
    """ if location else ""

    rejection_html = f"""
    <div style="background: #fef2f2; border: 1px solid #fecaca; border-radius: 12px; padding: 16px; margin: 16px 0 0 0;">
        <p style="margin: 0 0 4px; font-size: 11px; color: #991b1b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Feedback / Rejection Note</p>
        <p style="margin: 0; font-size: 13px; color: #7f1d1d; line-height: 1.5;">{safe_rejection_reason}</p>
    </div>
    """ if (status_key == "rejected" and rejection_reason) else ""

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>{status_body_html}</p>
    
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Job Title</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 800; color: #0f172a;">{safe_job_title}</p>
                </td>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Company</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 700; color: #2563eb;">{safe_company_name}</p>
                </td>
            </tr>
            <tr>
                <td style="padding-bottom: 14px;" colspan="2">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Updated Status</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 800; color: #2563eb;">{safe_status_display}</p>
                </td>
            </tr>
            {prev_round_html}
            {round_html}
            {location_html}
        </table>
        {rejection_html}
    </div>
    
    <p>Log in to your Between Seeker Dashboard to view complete application details and proceed with next steps.</p>
    """

    rejection_text = f"\nNote: {rejection_reason}\n" if (status_key == "rejected" and rejection_reason) else ""
    text_body = f"Hi {seeker_name},\n\n{status_body_text}\n\nJob: {job_title}\nCompany: {company_name}\nStatus: {status_display}\n{rejection_text}\nView details: {cta_url}\n\n— Between AI Platform"

    html_email = build_between_email_html(
        title=title_html,
        subtitle=f"{safe_job_title} at {safe_company_name}",
        body_content_html=body_html,
        cta_text=cta_text,
        cta_url=_esc(cta_url),
        badge_text=badge
    )

    email_sent = send_email(to_email=seeker_email, subject=subject, html_body=html_email, text_body=text_body)


    return email_sent


def send_new_job_notification_to_follower(
    seeker_email: str,
    seeker_name: str,
    company_name: str,
    job_title: str,
    session_id: str,
    location: str = None,
    experience_level: str = None,
) -> bool:
    """
    Notify a follower of a company that a new job opening has been posted with full details.
    """
    subject = _clean_subject(f"New Role Posted: {job_title} at {company_name}")
    title = "New Job Opportunity"
    safe_seeker_name = _esc(seeker_name)
    safe_company_name = _esc(company_name)
    safe_job_title = _esc(job_title)
    subtitle = f"Posted by {safe_company_name}"
    badge = "Company Update"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/jobs/{quote(str(session_id), safe='')}")

    location_display = str(location) if location else "Remote / Flexible"
    safe_location_display = _esc(location_display)
    exp_display = f" &bull; {_esc(experience_level)}" if experience_level else ""

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p><strong>{safe_company_name}</strong>, a company you follow on Between, has just posted a new career opportunity for <strong>{safe_job_title}</strong>.</p>
    
    <div style="background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Job Title</p>
        <p style="margin: 0 0 10px; font-size: 17px; font-weight: 800; color: #1d4ed8;">{safe_job_title}</p>
        
        <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Company & Location</p>
        <p style="margin: 0; font-size: 14px; font-weight: 600; color: #1e40af;">{safe_company_name} &bull; {safe_location_display}{exp_display}</p>
    </div>
    
    <p>Check the full job description and submit your application directly on Between.</p>
    """

    text_body = f"Hi {seeker_name},\n\n{company_name} has posted a new job: {job_title} ({location_display}).\n\nApply now: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View Opening & Apply",
        cta_url=_esc(cta_url),
        badge_text=badge
    )

    email_sent = send_email(to_email=seeker_email, subject=subject, html_body=html_email, text_body=text_body)

    try:
        from api.models import JobSeekerAccount
        seeker = JobSeekerAccount.objects.filter(email=seeker_email).first()
        if seeker and seeker.phone:
            from api.services.brevo_service import send_sms
            sms_msg = f"Hi {seeker_name}, {company_name} has posted a new role: {job_title} ({location_display}). Apply now: {cta_url}"
            send_sms(recipient_phone=seeker.phone, message_content=sms_msg)
    except Exception as err:
        logger.warning("Brevo follower SMS notification failed (%s)", type(err).__name__)

    return email_sent


def send_welcome_email(
    user_email: str,
    user_name: str,
    role: str,
    custom_attributes: dict = None,
) -> bool:
    """
    Send a branded welcome email to new users across all three portals.
    """
    role_labels = {
        "seeker": "Job Seeker",
        "recruiter": "Recruiter",
        "developer": "Developer",
    }
    role_label = role_labels.get(role, "User")

    role_links = {
        "seeker": f"{FRONTEND_URL}/jobs",
        "recruiter": f"{FRONTEND_URL}/dashboard",
        "developer": f"{FRONTEND_URL}/developer",
    }
    cta_link = _safe_http_url(role_links.get(role, FRONTEND_URL), fallback=_safe_http_url(FRONTEND_URL))

    first_name = user_name.split()[0] if (user_name and str(user_name).strip()) else "User"
    subject = _clean_subject(f"Welcome to Between AI, {first_name}")
    title = "Welcome to Between AI"
    safe_user_name = _esc(user_name)
    safe_role_label = _esc(role_label)
    subtitle = f"Registration Confirmed as {safe_role_label}"
    badge = "Welcome"

    body_html = f"""
    <p>Hi <strong>{safe_user_name}</strong>,</p>
    <p>Welcome to Between AI — the intelligent hiring platform! Your account registration as a <strong>{safe_role_label}</strong> is complete.</p>
    
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 10px; font-size: 13px; font-weight: 700; color: #0f172a; text-transform: uppercase;">Getting Started Steps:</p>
        <ul style="margin: 0; padding-left: 20px; font-size: 13px; color: #475569; line-height: 1.8;">
            <li>Complete your profile for personalized matching</li>
            <li>Verify your email address and phone number</li>
            <li>Explore features directly from your dashboard</li>
        </ul>
    </div>
    <p style="font-size: 13px; color: #64748b;">If you have questions, our support team is available 24/7 at support@between.indevs.in.</p>
    """

    text_body = f"Hi {user_name},\n\nWelcome to Between AI! Your {role_label} account is ready.\n\nGo to dashboard: {cta_link}\n\n— Between AI Team"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Go to Dashboard",
        cta_url=_esc(cta_link),
        badge_text=badge
    )

    email_sent = send_email(to_email=user_email, subject=subject, html_body=html_email, text_body=text_body)


    return email_sent


def send_support_ticket_confirmation(user_email: str, user_name: str, ticket_id: str, subject_text: str, message_text: str) -> bool:
    """
    Send a confirmation email when a support ticket is created.
    """
    safe_name = _esc(user_name)
    safe_subject = _esc(subject_text)
    safe_message = _esc(message_text)

    ticket_short_id = str(ticket_id)[:8]
    safe_ticket_short_id = _esc(ticket_short_id)
    subject = _clean_subject(f"[Support Ticket #{ticket_short_id}] We have received your query")
    title = "Support Ticket Received"
    subtitle = f"Reference Ticket ID: #{safe_ticket_short_id}"
    badge = "Support Request"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/support?ticket_id={quote(str(ticket_id), safe='')}")

    body_html = f"""
    <p>Hi <strong>{safe_name}</strong>,</p>
    <p>We have received your support query. Our admin team is reviewing your ticket and will respond as soon as possible.</p>
    
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 8px; font-size: 13px; color: #334155;"><strong style="color: #64748b;">Subject:</strong> {safe_subject}</p>
        <p style="margin: 0; font-size: 13px; color: #334155;"><strong style="color: #64748b;">Message:</strong> {safe_message}</p>
    </div>
    
    <p style="font-size: 13px; color: #64748b;">You can track real-time admin replies or chat directly via the Support & Appeals Portal.</p>
    """

    text_body = f"Hi {user_name},\n\nWe have received your support ticket #{ticket_short_id}.\nSubject: {subject_text}\n\nTrack ticket: {cta_url}\n\n— Between Support Team"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Open Support Portal",
        cta_url=_esc(cta_url),
        badge_text=badge
    )

    return send_email(to_email=user_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# S1 — Round Unlocked: Notify seeker that a new assessment round has been opened
# ─────────────────────────────────────────────────────────────────────────────

def send_round_unlocked_to_seeker(
    seeker_email: str,
    seeker_name: str,
    job_title: str,
    company_name: str,
    round_name: str,
    round_type: str,
    test_link: str = None,
    result_date: str = None,
) -> bool:
    """
    Notify a job seeker that a new assessment round has been unlocked for them.
    Triggered when a recruiter forwards them to the next round.
    """
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    safe_company_name = _esc(company_name)
    safe_round_name = _esc(round_name)
    safe_result_date = _esc(result_date) if result_date else ""

    subject = _clean_subject(f"New Assessment Unlocked — {round_name} for {job_title}")
    title = "Assessment Round Unlocked"
    subtitle = f"{safe_job_title} at {safe_company_name}"
    badge = "New Round"

    default_apps_url = _safe_http_url(f"{FRONTEND_URL}/jobs/applications")
    safe_test_link = _safe_http_url(test_link, fallback="", require_trusted_origin=True)
    if safe_test_link:
        cta_url = safe_test_link
        cta_text = "Start Assessment"
    else:
        cta_url = default_apps_url
        cta_text = "View Application"

    round_type_labels = {
        "mcq": "Multiple Choice Quiz",
        "coding": "Technical Coding Challenge",
        "interview": "AI Video Interview",
    }
    raw_round_type = str(round_type or "").strip()
    round_type_display = round_type_labels.get(
        raw_round_type.lower(),
        raw_round_type.title() if raw_round_type else "Assessment",
    )
    safe_round_type_display = _esc(round_type_display)

    result_date_html = f"""
    <tr>
        <td colspan="2" style="padding-bottom: 12px;">
            <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;">Result Announcement</p>
            <p style="margin: 0; font-size: 13px; font-weight: 600; color: #475569;">{safe_result_date}</p>
        </td>
    </tr>
    """ if result_date else ""

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>The hiring team has unlocked a new assessment round for your application to <strong>{safe_job_title}</strong> at <strong>{safe_company_name}</strong>.</p>

    <div style="background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Round Name</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 800; color: #1d4ed8;">{safe_round_name}</p>
                </td>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Round Type</p>
                    <p style="margin: 0; font-size: 13px; font-weight: 700; color: #1e40af;">{safe_round_type_display}</p>
                </td>
            </tr>
            <tr>
                <td style="padding-bottom: 12px;" colspan="2">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Position</p>
                    <p style="margin: 0; font-size: 13px; font-weight: 600; color: #2563eb;">{safe_job_title} &bull; {safe_company_name}</p>
                </td>
            </tr>
            {result_date_html}
        </table>
    </div>

    <p>Please log in to your Between Seeker Dashboard or click the button below to access your assessment details before the deadline.</p>
    """

    text_body = f"Hi {seeker_name},\n\nThe hiring team has unlocked a new assessment round '{round_name}' ({round_type_display}) for {job_title} at {company_name}.\n\nNext step: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text=cta_text,
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=seeker_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# R1 — Round Completed: Notify recruiter that a candidate has submitted a round
# ─────────────────────────────────────────────────────────────────────────────

def send_round_completed_to_recruiter(
    recruiter_email: str,
    company_name: str,
    candidate_name: str,
    job_title: str,
    round_name: str,
    round_type: str,
    score: float = None,
    session_id: str = None,
) -> bool:
    """
    Notify a recruiter that a candidate has completed a round submission.
    Triggered after submit_mcq, submit_coding, or finalize_interview.
    """
    safe_company_name = _esc(company_name)
    safe_candidate_name = _esc(candidate_name)
    safe_job_title = _esc(job_title)
    safe_round_name = _esc(round_name)
    subject = _clean_subject(f"Round Submitted — {candidate_name} completed {round_name} for {job_title}")
    title = "Candidate Round Submitted"
    subtitle = f"{safe_round_name} — {safe_job_title}"
    badge = "Round Complete"
    cta_url = _safe_http_url(
        f"{FRONTEND_URL}/dashboard/sessions/{quote(str(session_id), safe='')}" if session_id else f"{FRONTEND_URL}/dashboard"
    )

    round_type_labels = {
        "mcq": "Multiple Choice Quiz",
        "coding": "Technical Coding Challenge",
        "interview": "AI Video Interview",
    }
    raw_round_type = str(round_type or "").strip()
    round_type_display = round_type_labels.get(
        raw_round_type.lower(),
        raw_round_type.title() if raw_round_type else "Assessment",
    )
    safe_round_type_display = _esc(round_type_display)

    score_html = f"""
    <tr>
        <td style="padding-bottom: 12px;">
            <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Score</p>
            <p style="margin: 0; font-size: 16px; font-weight: 800; color: #059669;">{int(score)}%</p>
        </td>
    </tr>
    """ if score is not None else ""

    body_html = f"""
    <p>Hi <strong>{safe_company_name}</strong>,</p>
    <p>A candidate has just completed their assessment round for the <strong>{safe_job_title}</strong> position. Their submission is ready for your review.</p>

    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Candidate</p>
                    <p style="margin: 0; font-size: 16px; font-weight: 800; color: #0f172a;">{safe_candidate_name}</p>
                </td>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Position</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #2563eb;">{safe_job_title}</p>
                </td>
            </tr>
            <tr>
                <td style="padding-bottom: 12px;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Round</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #1e293b;">{safe_round_name} &bull; {safe_round_type_display}</p>
                </td>
            </tr>
            {score_html}
        </table>
    </div>

    <p>Log in to your Between Recruiter Dashboard to review the full submission, scores, and decide whether to advance or reject this candidate.</p>
    """

    text_body = f"Hi {company_name},\n\n{candidate_name} has submitted their {round_name} for {job_title}.\n\nReview now: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Review Submission",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=recruiter_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# R2 — High-Match Alert: Notify recruiter when a 80%+ match candidate applies
# ─────────────────────────────────────────────────────────────────────────────

def send_high_match_alert_to_recruiter(
    recruiter_email: str,
    company_name: str,
    seeker_name: str,
    job_title: str,
    match_score: float,
    session_id: str,
    seeker_skills: list = None,
) -> bool:
    """
    Special premium email to recruiter when a candidate with >= 80% match score applies.
    Highlights skills match and prompts urgent review.
    """
    safe_company_name = _esc(company_name)
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    subject = _clean_subject(f"High-Match Candidate Alert — {seeker_name} ({int(match_score)}% Match) for {job_title}")
    title = "High-Match Candidate Applied"
    subtitle = f"{int(match_score)}% Compatibility Score — {safe_job_title}"
    badge = "Top Candidate"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/dashboard/sessions/{quote(str(session_id), safe='')}")

    top_skills = seeker_skills[:8] if seeker_skills else []
    skills_html = "".join([
        f'<span style="display: inline-block; background: rgba(37, 99, 235, 0.08); border: 1px solid rgba(37, 99, 235, 0.2); border-radius: 20px; padding: 3px 12px; margin: 3px; font-size: 12px; font-weight: 600; color: #1d4ed8;">{_esc(s)}</span>'
        for s in top_skills
    ]) if top_skills else '<p style="color: #64748b; font-size: 13px;">Skills info available in the candidate profile.</p>'

    body_html = f"""
    <p>Hi <strong>{safe_company_name}</strong>,</p>
    <p>A <strong>top-tier candidate</strong> just applied for the <strong>{safe_job_title}</strong> position with an exceptional compatibility score. We recommend reviewing this candidate as a priority.</p>

    <div style="background: linear-gradient(135deg, #eff6ff 0%, #f0fdf4 100%); border: 1.5px solid #bfdbfe; border-radius: 16px; padding: 24px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Candidate</p>
                    <p style="margin: 0; font-size: 18px; font-weight: 900; color: #0f172a;">{safe_seeker_name}</p>
                </td>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase;">Match Score</p>
                    <p style="margin: 0; font-size: 28px; font-weight: 900; color: #059669;">{int(match_score)}%</p>
                </td>
            </tr>
            <tr>
                <td colspan="2" style="padding-bottom: 14px;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Applied For</p>
                    <p style="margin: 0; font-size: 15px; font-weight: 700; color: #2563eb;">{safe_job_title}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2">
                    <p style="margin: 0 0 8px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Matched Skills</p>
                    <div style="line-height: 2;">{skills_html}</div>
                </td>
            </tr>
        </table>
    </div>

    <p>This candidate's profile is highly aligned with your job requirements. Log in to review their full resume, ATS score breakdown, and take action immediately.</p>
    """

    text_body = f"Hi {company_name},\n\nHigh-Match Alert: {seeker_name} applied for {job_title} with a {int(match_score)}% match score.\n\nReview now: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Review Top Candidate",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=recruiter_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# S2 — LEGACY / DEPRECATED: Round Score Result
# DO NOT CALL without Phase 3B recruiter-approved release gating.
# Use api.services.assessment_result_release_service.send_approved_result_email instead.
# ─────────────────────────────────────────────────────────────────────────────

def send_round_score_to_seeker(
    seeker_email: str,
    seeker_name: str,
    job_title: str,
    company_name: str,
    round_name: str,
    round_type: str,
    score: float,
    correct_count: int = None,
    total_count: int = None,
    passed_count: int = None,
    total_problems: int = None,
) -> bool:
    """
    LEGACY / DEPRECATED — DO NOT CALL without Phase 3B recruiter-approved release gating.

    Retained strictly for signature backward compatibility. New and migrated flows must
    dispatch released assessment results via
    `api.services.assessment_result_release_service.send_approved_result_email`.
    """
    logger.warning(
        "Deprecated send_round_score_to_seeker invoked; use Phase 3B approved result release gating."
    )
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    safe_company_name = _esc(company_name)
    safe_round_name = _esc(round_name)
    subject = _clean_subject(f"Your Result — {round_name} for {job_title} at {company_name}")
    title = "Assessment Result"
    subtitle = f"{safe_round_name} — {safe_job_title} at {safe_company_name}"
    badge = "Score Released"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/jobs/applications")

    score_int = int(score)
    if score_int >= 80:
        score_color = "#059669"  # green
        score_label = "Excellent"
        result_bg = "#f0fdf4"
        result_border = "#bbf7d0"
    elif score_int >= 60:
        score_color = "#d97706"  # amber
        score_label = "Good"
        result_bg = "#fffbeb"
        result_border = "#fde68a"
    else:
        score_color = "#dc2626"  # red
        score_label = "Needs Improvement"
        result_bg = "#fef2f2"
        result_border = "#fecaca"

    # Build breakdown row based on round type
    breakdown_html = ""
    if round_type == "mcq" and correct_count is not None and total_count:
        breakdown_html = f"""
        <tr>
            <td colspan="2" style="padding-bottom: 12px;">
                <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Questions Correct</p>
                <p style="margin: 0; font-size: 14px; font-weight: 800; color: #1e293b;">{_esc(correct_count)} / {_esc(total_count)}</p>
            </td>
        </tr>
        """
    elif round_type == "coding" and passed_count is not None and total_problems:
        breakdown_html = f"""
        <tr>
            <td colspan="2" style="padding-bottom: 12px;">
                <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Problems Solved</p>
                <p style="margin: 0; font-size: 14px; font-weight: 800; color: #1e293b;">{_esc(passed_count)} / {_esc(total_problems)}</p>
            </td>
        </tr>
        """

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>Your submission for the <strong>{safe_round_name}</strong> assessment has been evaluated. Here is your result:</p>

    <div style="background: {result_bg}; border: 1.5px solid {result_border}; border-radius: 16px; padding: 24px; margin: 20px 0; text-align: center;">
        <p style="margin: 0 0 4px; font-size: 12px; font-weight: 700; text-transform: uppercase; color: {score_color}; letter-spacing: 1px;">Your Score</p>
        <p style="margin: 0 0 4px; font-size: 52px; font-weight: 900; color: {score_color}; line-height: 1;">{score_int}%</p>
        <p style="margin: 0; font-size: 14px; font-weight: 700; color: {score_color};">{score_label}</p>
    </div>

    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 16px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Round</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #1e293b;">{safe_round_name}</p>
                </td>
                <td style="padding-bottom: 12px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Company</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #2563eb;">{safe_company_name}</p>
                </td>
            </tr>
            {breakdown_html}
        </table>
    </div>

    <p>Your result has been submitted to the hiring team. You can track your application status anytime from your Between Seeker Dashboard.</p>
    """

    text_body = f"Hi {seeker_name},\n\nYour {round_name} result for {job_title} at {company_name}: {score_int}% ({score_label})\n\nTrack application: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View Application Status",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=seeker_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# R4 — Parse Quota Warning: Notify recruiter when 80% of monthly parse quota is used
# ─────────────────────────────────────────────────────────────────────────────

def send_parse_quota_warning_to_recruiter(
    recruiter_email: str,
    company_name: str,
    used: int,
    limit: int,
    tier: str,
    resets_on: str = "first of next month",
) -> bool:
    """
    Warn a recruiter that they have consumed 80% or more of their monthly parse quota.
    Triggered inside the check_rate_limit decorator after incrementing Redis counter.
    """
    percent_used = int((used / limit) * 100) if limit > 0 else 0
    remaining = limit - used
    bar_width = min(percent_used, 100)
    bar_color = "#dc2626" if percent_used >= 90 else "#d97706"
    tier_display = str(tier or "").title()
    safe_company_name = _esc(company_name)
    safe_tier_display = _esc(tier_display)
    safe_resets_on = _esc(resets_on)

    subject = _clean_subject(f"Parse Quota Warning — {used}/{limit} parses used this month")
    title = "Monthly Parse Quota Warning"
    subtitle = f"You have used {used} of {limit} resume parses ({percent_used}%)"
    badge = "Quota Alert"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/dashboard/settings?tab=billing")

    body_html = f"""
    <p>Hi <strong>{safe_company_name}</strong>,</p>
    <p>You have used <strong>{percent_used}%</strong> of your monthly resume parse quota on the <strong>{safe_tier_display}</strong> plan. Only <strong>{remaining} parses</strong> remain before your limit is reached.</p>

    <div style="background: #fffbeb; border: 1.5px solid #fde68a; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #92400e; font-weight: 700; text-transform: uppercase;">Parses Used</p>
                    <p style="margin: 0; font-size: 22px; font-weight: 900; color: #b45309;">{used}</p>
                </td>
                <td style="padding-bottom: 14px; width: 50%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #92400e; font-weight: 700; text-transform: uppercase;">Monthly Limit</p>
                    <p style="margin: 0; font-size: 22px; font-weight: 900; color: #92400e;">{limit}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2" style="padding-bottom: 8px;">
                    <p style="margin: 0 0 6px; font-size: 11px; color: #92400e; font-weight: 700; text-transform: uppercase;">Usage</p>
                    <div style="background: #fef3c7; border-radius: 999px; height: 10px; overflow: hidden;">
                        <div style="background: {bar_color}; width: {bar_width}%; height: 100%; border-radius: 999px;"></div>
                    </div>
                    <p style="margin: 6px 0 0; font-size: 12px; color: #78350f; font-weight: 600;">{percent_used}% used &bull; Resets {safe_resets_on}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2" style="padding-top: 8px;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #92400e; font-weight: 700; text-transform: uppercase;">Current Plan</p>
                    <p style="margin: 0; font-size: 14px; font-weight: 700; color: #b45309;">{safe_tier_display} Plan</p>
                </td>
            </tr>
        </table>
    </div>

    <p>To avoid disruption to your hiring workflow, consider upgrading your plan for higher monthly parse limits and additional features.</p>
    """

    text_body = f"Hi {company_name},\n\nWarning: You have used {used}/{limit} ({percent_used}%) of your monthly parse quota on the {tier_display} plan.\n\nUpgrade plan: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Upgrade Plan",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=recruiter_email, subject=subject, html_body=html_email, text_body=text_body)


def send_new_review_notification_to_company(
    company_email: str,
    company_name: str,
    seeker_name: str,
    rating: int,
    review_text: str,
    company_id: str,
) -> bool:
    """
    Notify a company recruiter via email that a job seeker has submitted a new review for their company.
    """
    safe_company_name = _esc(company_name)
    safe_seeker_name = _esc(seeker_name)
    safe_review_text = _esc(review_text)
    subject = _clean_subject(f"New {rating}-Star Company Review from {seeker_name} — Between AI")
    title = "New Review Received"
    subtitle = f"Company: {safe_company_name}"
    badge = "New Company Review"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/jobs/companies/{quote(str(company_id), safe='')}")

    # Rating stars HTML
    stars_html = "".join([
        '<span style="color: #f59e0b; font-size: 18px; line-height: 1;">★</span>' if i < rating
        else '<span style="color: #cbd5e1; font-size: 18px; line-height: 1;">☆</span>'
        for i in range(5)
    ])

    body_html = f"""
    <p>Hi <strong>{safe_company_name}</strong>,</p>
    <p>A candidate on Between has just submitted a new review for your company.</p>

    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 16px; padding: 22px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px; width: 60%;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Reviewer</p>
                    <p style="margin: 0; font-size: 16px; font-weight: 800; color: #0f172a;">{safe_seeker_name}</p>
                </td>
                <td style="padding-bottom: 12px; width: 40%; text-align: right;">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Rating</p>
                    <div style="margin: 0;">{stars_html} <strong style="font-size: 14px; color: #0f172a; margin-left: 4px;">{_esc(rating)}/5</strong></div>
                </td>
            </tr>
            <tr>
                <td colspan="2" style="padding-top: 8px; border-top: 1px dashed #cbd5e1;">
                    <p style="margin: 8px 0 4px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Review Text</p>
                    <p style="margin: 0; font-size: 14px; color: #334155; font-style: italic; line-height: 1.6;">"{safe_review_text}"</p>
                </td>
            </tr>
        </table>
    </div>

    <p style="font-size: 13px; color: #64748b;">
        You can view this review and publish an official response directly on your company profile page.
    </p>
    """

    text_body = f"Hi {company_name},\n\n{seeker_name} left a {rating}-star review for your company:\n\n\"{review_text}\"\n\nView and respond: {cta_url}\n\n— Between AI Platform"
    
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View Company Profile & Respond",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=company_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# Auth & Security Emails
# ─────────────────────────────────────────────────────────────────────────────

def send_otp_email(to_email: str, user_name: str, otp_code: str, purpose: str = "Email Verification") -> bool:
    """
    Send a 6-digit OTP code for email verification, login authentication, or 2FA.
    """
    safe_user_name = _esc(user_name)
    safe_otp_code = _esc(otp_code)
    safe_purpose = _esc(purpose)
    subject = _clean_subject(f"Your Verification Code: {otp_code} — Between AI")
    title = f"{safe_purpose} Code"
    subtitle = "Use this security code to verify your action"
    badge = "Security OTP"

    body_html = f"""
    <p>Hi <strong>{safe_user_name}</strong>,</p>
    <p>Please use the following 6-digit verification code to complete your <strong>{safe_purpose}</strong> request on Between AI:</p>

    <div style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); border-radius: 16px; padding: 28px; margin: 24px 0; text-align: center;">
        <p style="margin: 0 0 6px; font-size: 11px; font-weight: 700; text-transform: uppercase; color: #94a3b8; letter-spacing: 1.5px;">Verification Code</p>
        <p style="margin: 0; font-size: 42px; font-weight: 900; color: #38bdf8; letter-spacing: 8px; font-family: 'Courier New', monospace;">{safe_otp_code}</p>
        <p style="margin: 10px 0 0; font-size: 12px; color: #64748b;">This code is valid for 10 minutes. Do not share it with anyone.</p>
    </div>

    <p style="font-size: 13px; color: #64748b;">If you did not request this verification code, please ignore this email or contact support immediately at <a href="mailto:support@between.indevs.in" style="color: #2563eb;">support@between.indevs.in</a>.</p>
    """

    text_body = f"Hi {user_name},\n\nYour {purpose} code is: {otp_code}\nValid for 10 minutes.\n\n— Between AI Security"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


def send_password_reset_email(to_email: str, user_name: str, reset_url: str = None, otp_code: str = None) -> bool:
    """
    Send password reset instructions with direct link and/or OTP.
    """
    safe_user_name = _esc(user_name)
    safe_otp_code = _esc(otp_code) if otp_code else ""
    subject = _clean_subject("Password Reset Request — Between AI")
    title = "Reset Your Password"
    subtitle = "Follow instructions below to reset your account password"
    badge = "Account Security"
    cta_url = _safe_http_url(
        reset_url,
        fallback=_safe_http_url(f"{FRONTEND_URL}/reset-password"),
        require_trusted_origin=True,
    )

    otp_block = f"""
    <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 18px; margin: 16px 0; text-align: center;">
        <p style="margin: 0 0 4px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Reset Security Code</p>
        <p style="margin: 0; font-size: 32px; font-weight: 900; color: #2563eb; letter-spacing: 4px;">{safe_otp_code}</p>
    </div>
    """ if otp_code else ""

    body_html = f"""
    <p>Hi <strong>{safe_user_name}</strong>,</p>
    <p>We received a request to reset your password for your Between AI account.</p>
    {otp_block}
    <p>Click the button below to securely update your password:</p>
    """

    text_body = f"Hi {user_name},\n\nReset your password for Between AI:\n{cta_url}\n\n— Between AI Security"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Reset Password Now",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


def send_new_login_alert_email(to_email: str, user_name: str, ip_address: str = "Unknown", device_info: str = "Unknown Device", login_time: str = None) -> bool:
    """
    Send a security notification when a user logs in from a new device or IP.
    """
    subject = _clean_subject("Security Alert: New Sign-in to Your Account — Between AI")
    title = "New Device Sign-In Alert"
    subtitle = "Account Activity Notification"
    badge = "Security Notice"

    from datetime import datetime
    time_str = login_time or datetime.now().strftime("%B %d, %Y at %I:%M %p UTC")
    safe_user_name = _esc(user_name)
    safe_time_str = _esc(time_str)
    safe_ip_address = _esc(ip_address)
    safe_device_info = _esc(device_info)
    cta_url = _safe_http_url(f"{FRONTEND_URL}/settings/security")

    body_html = f"""
    <p>Hi <strong>{safe_user_name}</strong>,</p>
    <p>Your Between AI account was just accessed from a new device or location.</p>

    <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 10px; width: 40%;">
                    <p style="margin: 0; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Date & Time</p>
                    <p style="margin: 2px 0 0; font-size: 13px; font-weight: 700; color: #0f172a;">{safe_time_str}</p>
                </td>
                <td style="padding-bottom: 10px; width: 60%;">
                    <p style="margin: 0; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">IP Address</p>
                    <p style="margin: 2px 0 0; font-size: 13px; font-weight: 700; color: #2563eb;">{safe_ip_address}</p>
                </td>
            </tr>
            <tr>
                <td colspan="2">
                    <p style="margin: 0; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Device & Browser</p>
                    <p style="margin: 2px 0 0; font-size: 13px; font-weight: 600; color: #334155;">{safe_device_info}</p>
                </td>
            </tr>
        </table>
    </div>

    <p style="font-size: 13px; color: #64748b;">If this was you, no action is needed. If you didn't authorize this login, please reset your password immediately.</p>
    """

    text_body = f"Hi {user_name},\n\nNew sign-in detected on your account.\nTime: {time_str}\nIP: {ip_address}\nDevice: {device_info}\n\n— Between AI Security"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Secure Account",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# Seeker Intelligence & Offer Emails
# ─────────────────────────────────────────────────────────────────────────────

def send_resume_audit_report_email(
    to_email: str,
    seeker_name: str,
    ats_score: float,
    formatting_score: float = None,
    missing_keywords: list = None,
    strengths: list = None,
    recommendations: list = None,
) -> bool:
    """
    Send an AI Resume Audit summary digest email to a job seeker.
    """
    safe_seeker_name = _esc(seeker_name)
    subject = _clean_subject(f"Your AI Resume Audit Report — {int(ats_score)}% ATS Compatibility")
    title = "AI Resume Audit Complete"
    subtitle = "Comprehensive ATS & Content Analysis"
    badge = "AI Audit Report"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/seeker/resume-audit")

    ats_int = int(ats_score)
    color = "#059669" if ats_int >= 75 else ("#d97706" if ats_int >= 50 else "#dc2626")

    kw_html = "".join([
        f'<span style="display: inline-block; background: #fee2e2; border: 1px solid #fca5a5; border-radius: 14px; padding: 2px 10px; margin: 3px; font-size: 12px; color: #991b1b;">{_esc(k)}</span>'
        for k in (missing_keywords or [])[:6]
    ]) or "<span style='font-size:12px; color:#64748b;'>No critical missing keywords!</span>"
    rec_html = "".join([
        f'<li style="margin-bottom: 6px;">{_esc(r)}</li>'
        for r in (recommendations or [])[:3]
    ]) or "<li>Keep your experience bullets quantifiable with numbers and metrics.</li>"

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>Your resume has been analyzed by Between AI's recruitment intelligence parser. Here is your evaluation report:</p>

    <div style="background: linear-gradient(135deg, #f8fafc 0%, #eff6ff 100%); border: 1.5px solid #bfdbfe; border-radius: 16px; padding: 24px; margin: 20px 0; text-align: center;">
        <p style="margin: 0 0 4px; font-size: 11px; font-weight: 700; text-transform: uppercase; color: #64748b;">Overall ATS Score</p>
        <p style="margin: 0; font-size: 50px; font-weight: 900; color: {color}; line-height: 1;">{ats_int}%</p>
    </div>

    <div style="background: #ffffff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 20px; margin: 16px 0;">
        <p style="margin: 0 0 8px; font-size: 11px; font-weight: 700; color: #991b1b; text-transform: uppercase;">Top Missing Industry Keywords</p>
        <div>{kw_html}</div>

        <p style="margin: 16px 0 8px; font-size: 11px; font-weight: 700; color: #1e40af; text-transform: uppercase;">Top Actionable Improvements</p>
        <ul style="margin: 0; padding-left: 18px; font-size: 13px; color: #334155; line-height: 1.6;">
            {rec_html}
        </ul>
    </div>

    <p style="font-size: 13px; color: #64748b;">Log in to your Between dashboard to view the full detailed breakdown and optimization tools.</p>
    """

    text_body = f"Hi {seeker_name},\n\nYour AI Resume Audit Score: {ats_int}%\n\nView full report: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View Full Audit Report",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


def send_offer_letter_email(
    to_email: str,
    seeker_name: str,
    job_title: str,
    company_name: str,
    salary: str = None,
    start_date: str = None,
    onboarding_link: str = None,
) -> bool:
    """
    Send an official offer extended email when a candidate status updates to 'hired'.
    """
    safe_seeker_name = _esc(seeker_name)
    safe_job_title = _esc(job_title)
    safe_company_name = _esc(company_name)
    safe_salary = _esc(salary) if salary else ""
    safe_start_date = _esc(start_date) if start_date else ""
    subject = _clean_subject(f"Official Offer Extended: {job_title} at {company_name}!")
    title = "Congratulations! Employment Offer"
    subtitle = f"Official Offer for {safe_job_title}"
    badge = "Offer Extended"
    cta_url = _safe_http_url(onboarding_link, fallback=_safe_http_url(f"{FRONTEND_URL}/jobs/applications"))

    salary_html = f"""
    <tr>
        <td style="padding-bottom: 10px; width: 50%;">
            <p style="margin: 0; font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase;">Compensation Package</p>
            <p style="margin: 2px 0 0; font-size: 15px; font-weight: 800; color: #14532d;">{safe_salary}</p>
        </td>
    </tr>
    """ if salary else ""

    start_date_html = f"""
    <tr>
        <td style="padding-bottom: 10px;">
            <p style="margin: 0; font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase;">Target Start Date</p>
            <p style="margin: 2px 0 0; font-size: 14px; font-weight: 700; color: #166534;">{safe_start_date}</p>
        </td>
    </tr>
    """ if start_date else ""

    body_html = f"""
    <p>Hi <strong>{safe_seeker_name}</strong>,</p>
    <p>Great news! The hiring team at <strong>{safe_company_name}</strong> is pleased to extend an official employment offer to you for the position of <strong>{safe_job_title}</strong>.</p>

    <div style="background: linear-gradient(135deg, #f0fdf4 0%, #dcfce7 100%); border: 1.5px solid #86efac; border-radius: 16px; padding: 24px; margin: 20px 0;">
        <table role="presentation" width="100%" border="0" cellspacing="0" cellpadding="0">
            <tr>
                <td style="padding-bottom: 12px;" colspan="2">
                    <p style="margin: 0 0 2px; font-size: 11px; color: #166534; font-weight: 700; text-transform: uppercase;">Position</p>
                    <p style="margin: 0; font-size: 18px; font-weight: 900; color: #14532d;">{safe_job_title} &bull; {safe_company_name}</p>
                </td>
            </tr>
            {salary_html}
            {start_date_html}
        </table>
    </div>

    <p>Please click the button below to view and accept your offer letter and complete your onboarding documentation on Between.</p>
    """

    text_body = f"Hi {seeker_name},\n\nCongratulations! The hiring team at {company_name} has extended an official offer for {job_title}.\n\nView Offer: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View & Accept Offer",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


# ─────────────────────────────────────────────────────────────────────────────
# Recruiter Team & Support Admin Mails
# ─────────────────────────────────────────────────────────────────────────────

def send_recruiter_team_invite_email(to_email: str, inviter_name: str, company_name: str, invite_url: str, role_title: str = "Recruiter") -> bool:
    """
    Send a team invitation email to join a company hiring workspace.
    """
    safe_inviter_name = _esc(inviter_name)
    safe_company_name = _esc(company_name)
    safe_role_title = _esc(role_title)
    subject = _clean_subject(f"Invitation to join {company_name}'s Hiring Team — Between AI")
    title = "Hiring Team Invitation"
    subtitle = f"Join {safe_company_name} on Between AI"
    badge = "Team Invite"
    cta_url = _safe_http_url(
        invite_url,
        fallback=_safe_http_url(f"{FRONTEND_URL}/register?role=recruiter"),
        require_trusted_origin=True,
    )

    body_html = f"""
    <p>Hi there,</p>
    <p><strong>{safe_inviter_name}</strong> has invited you to join the recruitment team for <strong>{safe_company_name}</strong> on Between AI as a <strong>{safe_role_title}</strong>.</p>

    <div style="background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 4px; font-size: 11px; color: #1e40af; font-weight: 700; text-transform: uppercase;">Company Workspace</p>
        <p style="margin: 0; font-size: 16px; font-weight: 800; color: #1d4ed8;">{safe_company_name}</p>
    </div>

    <p>Click below to accept your invitation and access candidate applications, ATS match pipelines, and interview tools.</p>
    """

    text_body = f"Hi,\n\n{inviter_name} invited you to join {company_name} on Between AI.\n\nAccept Invite: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Accept Team Invitation",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


def send_support_admin_reply_email(to_email: str, user_name: str, ticket_id: str, ticket_subject: str, admin_reply_text: str) -> bool:
    """
    Send an email notification to user when support admin replies to a ticket.
    """
    safe_name = _esc(user_name)
    safe_subject = _esc(ticket_subject)
    safe_reply = _esc(admin_reply_text)
    ticket_short_id = str(ticket_id)[:8]
    safe_ticket_short_id = _esc(ticket_short_id)

    subject = _clean_subject(f"[Re: Ticket #{ticket_short_id}] Response from Between Support")
    title = "Support Ticket Update"
    subtitle = f"Reply to Ticket #{safe_ticket_short_id}"
    badge = "Support Update"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/support?ticket_id={quote(str(ticket_id), safe='')}")

    body_html = f"""
    <p>Hi <strong>{safe_name}</strong>,</p>
    <p>Our support admin team has posted a reply regarding your query (<strong>{safe_subject}</strong>):</p>

    <div style="background: #f8fafc; border: 1.5px solid #cbd5e1; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 6px; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase;">Support Desk Response</p>
        <p style="margin: 0; font-size: 14px; color: #0f172a; line-height: 1.6; white-space: pre-wrap;">{safe_reply}</p>
    </div>

    <p style="font-size: 13px; color: #64748b;">You can reply directly or track ticket status anytime on the Support Portal.</p>
    """

    text_body = f"Hi {user_name},\n\nSupport response for ticket #{ticket_short_id}:\n\n\"{admin_reply_text}\"\n\nView ticket: {cta_url}\n\n— Between Support Team"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="View Support Thread",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


def send_developer_api_key_email(to_email: str, dev_name: str, key_name: str, masked_key: str) -> bool:
    """
    Send developer API key creation confirmation.
    """
    safe_dev_name = _esc(dev_name)
    safe_key_name = _esc(key_name)
    safe_masked_key = _esc(masked_key)
    subject = _clean_subject(f"API Key Generated: {key_name} — Between Developer Portal")
    title = "API Key Created"
    subtitle = f"Developer Portal &bull; {safe_key_name}"
    badge = "Developer Alert"
    cta_url = _safe_http_url(f"{FRONTEND_URL}/developer/keys")

    body_html = f"""
    <p>Hi <strong>{safe_dev_name}</strong>,</p>
    <p>A new API Key named <strong>{safe_key_name}</strong> has been generated for your Between Developer account.</p>

    <div style="background: #0f172a; border-radius: 14px; padding: 20px; margin: 20px 0;">
        <p style="margin: 0 0 4px; font-size: 11px; color: #94a3b8; font-weight: 700; text-transform: uppercase;">Masked API Key</p>
        <p style="margin: 0; font-size: 16px; font-weight: 800; color: #38bdf8; font-family: monospace;">{safe_masked_key}</p>
    </div>

    <p style="font-size: 13px; color: #64748b;">Keep your secret keys secure and never check them into public code repositories.</p>
    """

    text_body = f"Hi {dev_name},\n\nAPI Key '{key_name}' created: {masked_key}.\n\nDeveloper portal: {cta_url}\n\n— Between AI Platform"
    html_email = build_between_email_html(
        title=title,
        subtitle=subtitle,
        body_content_html=body_html,
        cta_text="Manage Developer Keys",
        cta_url=_esc(cta_url),
        badge_text=badge
    )
    return send_email(to_email=to_email, subject=subject, html_body=html_email, text_body=text_body)


