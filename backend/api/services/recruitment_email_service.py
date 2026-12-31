"""
Recruitment Email Template & Bulk Dispatch Service (Phase 1 / Phase 3L)
───────────────────────────────────────────────────────────────────────
Provides:
- 8 canonical editable templates (Aptitude, Coding, AI Interview, Human Interview,
  Shortlisting, Offer, Rejection, Custom).
- Strict HTML sanitization & safe {{variable}} interpolation (prevents XSS /
  template-injection).
- Preview rendering reusing Between AI's existing branded HTML shell.
- Validated FK linking (candidate, session, round, attempt) with ownership checks.
- Structured delivery outcomes via send_email_with_metadata() (sent / failed / unknown),
  delivery_mode reporting (local_mock vs live_provider), secret/token redaction
  (including ZOHO_CPAAS_API_KEY and BREVO_API_KEY), idempotency-key dedup, and
  unknown-delivery retry blocking.
- Explicit reconciliation of unknown deliveries with transaction + row locking
  and AdminAuditLog entries.
"""

from datetime import timedelta
from html import escape as html_escape
import logging
import re
from typing import Dict, List, Optional, Tuple
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
import httpx

from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    EmailTemplate,
    RecruitmentEmailLog,
    Session,
    SessionRound,
)
from api.services.email_service import build_between_email_html, send_email_with_metadata
from api.services.zeptomail_backend import mask_email, sanitize_error_text

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_DANGEROUS_TAG_RE = re.compile(
    r"(?is)<\s*(script|style|iframe|object|embed|applet|meta|link|form|base)\b.*?>.*?(<\s*/\s*\1\s*>|$)"
)
_SELF_CLOSING_DANGEROUS_RE = re.compile(
    r"(?is)<\s*(script|style|iframe|object|embed|applet|meta|link|base)\b[^>]*/?\s*>"
)
_EVENT_HANDLER_RE = re.compile(r"""(?is)\s+on[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""")
_JS_URL_RE = re.compile(r"""(?is)(href|src)\s*=\s*(['"])\s*(?:javascript|data|vbscript):.*?\2""")
_TOKEN_PARAM_RE = re.compile(r"([?&](?:token|access_token|jwt|secret)=)([^&\s\"'<>]+)", re.IGNORECASE)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]+")

VALID_RECONCILE_RESOLUTIONS = {"mark_sent", "mark_failed_for_retry"}
UNKNOWN_BLOCK_WINDOW_DAYS = 30
MIN_RECONCILE_REASON_LEN = 5
MAX_RECONCILE_REASON_LEN = 500


class RecruitmentEmailError(Exception):
    """Structured domain error for recruitment email linking and reconciliation."""

    def __init__(self, message: str, status_code: int = 400, code: str = "invalid_request"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


ALLOWED_TEMPLATE_VARIABLES = [
    "candidate_name",
    "role_title",
    "company_name",
    "location",
    "stipend",
    "duration_minutes",
    "question_count",
    "passing_score",
    "deadline",
    "action_url",
    "action_label",
    "meeting_url",
    "interview_datetime",
    "joining_date",
    "custom_message",
    "contact_email",
]

DEFAULT_EMAIL_TEMPLATES: List[Dict[str, object]] = [
    {
        "slug": "aptitude",
        "name": "Aptitude / MCQ Test Invite",
        "template_type": "aptitude",
        "subject_template": "Shortlisted: Aptitude Assessment — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Congratulations! You have been shortlisted for the <strong>{{role_title}}</strong> role at <strong>{{company_name}}</strong>.</p>"
            "<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Stipend:</strong> {{stipend}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Duration:</strong> {{duration_minutes}} minutes ({{question_count}} questions)</p>"
            "<p style=\"margin:0;\"><strong>Deadline:</strong> {{deadline}}</p>"
            "</div>"
            "<p>{{custom_message}}</p>"
            "<p style=\"font-size:13px;color:#475569;\">Before the assessment begins, you will review a clear privacy notice and consent prompt for the required proctoring permissions. "
            "If you require any accessibility accommodation, please reply to {{contact_email}} before starting.</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "Congratulations! You have been shortlisted for the {{role_title}} role at {{company_name}}.\n"
            "Location: {{location}}\n"
            "Stipend: {{stipend}}\n"
            "Duration: {{duration_minutes}} minutes ({{question_count}} questions)\n"
            "Deadline: {{deadline}}\n\n"
            "{{custom_message}}\n\n"
            "Start assessment: {{action_url}}\n\n"
            "For accessibility accommodations or questions: {{contact_email}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "duration_minutes": "30",
            "question_count": "30",
            "passing_score": "50",
            "deadline": "Within 72 hours of receiving this email",
            "action_label": "Start Aptitude Test",
            "custom_message": "Please complete the Aptitude Assessment using the button below when you are in a quiet place with a stable internet connection.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "coding",
        "name": "Technical / Coding Test Invite",
        "template_type": "coding",
        "subject_template": "Coding Assessment Invite — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Great work so far! You have been invited to the <strong>Technical / Coding Assessment</strong> for the <strong>{{role_title}}</strong> role at <strong>{{company_name}}</strong>.</p>"
            "<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Stipend:</strong> {{stipend}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Duration:</strong> {{duration_minutes}} minutes</p>"
            "<p style=\"margin:0;\"><strong>Deadline:</strong> {{deadline}}</p>"
            "</div>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "You have been invited to the Technical / Coding Assessment for {{role_title}} at {{company_name}}.\n"
            "Location: {{location}} | Stipend: {{stipend}}\n"
            "Duration: {{duration_minutes}} minutes | Deadline: {{deadline}}\n\n"
            "{{custom_message}}\n\n"
            "Open coding round: {{action_url}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "duration_minutes": "60",
            "deadline": "Within 72 hours of receiving this email",
            "action_label": "Start Coding Assessment",
            "custom_message": "Write clean, working solutions using the built-in editor. Your work autosaves regularly.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "ai_interview",
        "name": "AI Interview Invite",
        "template_type": "ai_interview",
        "subject_template": "AI Interview Invitation — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Congratulations on advancing! You are invited to complete the <strong>AI Interview</strong> round for the <strong>{{role_title}}</strong> role at <strong>{{company_name}}</strong>.</p>"
            "<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Duration:</strong> {{duration_minutes}} minutes</p>"
            "<p style=\"margin:0;\"><strong>Deadline:</strong> {{deadline}}</p>"
            "</div>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "You are invited to complete the AI Interview round for {{role_title}} at {{company_name}}.\n"
            "Duration: {{duration_minutes}} minutes | Deadline: {{deadline}}\n\n"
            "{{custom_message}}\n\n"
            "Join AI Interview: {{action_url}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "duration_minutes": "25",
            "deadline": "Within 72 hours of receiving this email",
            "action_label": "Start AI Interview",
            "custom_message": "Ensure your microphone and camera are ready in a quiet, well-lit room.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "human_interview",
        "name": "Human Interview Invite",
        "template_type": "human_interview",
        "subject_template": "Interview Scheduled — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>We are excited to invite you to a <strong>Human Interview</strong> with the {{company_name}} team for the <strong>{{role_title}}</strong> role.</p>"
            "<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Date &amp; Time:</strong> {{interview_datetime}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0;\"><strong>Meeting Link:</strong> <a href=\"{{meeting_url}}\" style=\"color:#2563eb;\">{{meeting_url}}</a></p>"
            "</div>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "You are invited to a Human Interview for {{role_title}} at {{company_name}}.\n"
            "Date & Time: {{interview_datetime}}\n"
            "Location: {{location}}\n"
            "Meeting Link: {{meeting_url}}\n\n"
            "{{custom_message}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "interview_datetime": "To be confirmed",
            "meeting_url": "https://meet.google.com/",
            "action_label": "Join Interview",
            "custom_message": "Please join 5 minutes early and keep a brief overview of your recent projects handy.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "shortlisting",
        "name": "Shortlisting Notice",
        "template_type": "shortlisting",
        "subject_template": "You Have Been Shortlisted — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Congratulations! Your profile has been shortlisted for the <strong>{{role_title}}</strong> role at <strong>{{company_name}}</strong>.</p>"
            "<div style=\"background:#f0fdf4;border:1px solid #bbf7d0;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0;\"><strong>Stipend:</strong> {{stipend}}</p>"
            "</div>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "Congratulations! Your profile has been shortlisted for {{role_title}} at {{company_name}}.\n"
            "Location: {{location}} | Stipend: {{stipend}}\n\n"
            "{{custom_message}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "action_label": "View Application",
            "custom_message": "Our team will follow up shortly with the details and link for your next assessment stage.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "offer",
        "name": "Offer Letter / Selection",
        "template_type": "offer",
        "subject_template": "Offer Extended — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Congratulations! We are thrilled to offer you the <strong>{{role_title}}</strong> position at <strong>{{company_name}}</strong>.</p>"
            "<div style=\"background:#f0fdf4;border:1px solid #86efac;border-radius:12px;padding:16px;margin:18px 0;\">"
            "<p style=\"margin:0 0 6px;\"><strong>Location:</strong> {{location}}</p>"
            "<p style=\"margin:0 0 6px;\"><strong>Stipend / Compensation:</strong> {{stipend}}</p>"
            "<p style=\"margin:0;\"><strong>Target Joining Date:</strong> {{joining_date}}</p>"
            "</div>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "Congratulations! We are thrilled to offer you the {{role_title}} position at {{company_name}}.\n"
            "Location: {{location}} | Stipend: {{stipend}} | Joining Date: {{joining_date}}\n\n"
            "{{custom_message}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "joining_date": "To be confirmed",
            "action_label": "Respond to Offer",
            "custom_message": "Please reply to this email to confirm your acceptance and receive onboarding documentation.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "rejection",
        "name": "Rejection / Status Update",
        "template_type": "rejection",
        "subject_template": "Application Update — {{role_title}} at {{company_name}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>Thank you for taking the time to interview and engage with <strong>{{company_name}}</strong> for the <strong>{{role_title}}</strong> role.</p>"
            "<p>After careful consideration, we will not be moving forward with your application at this time. "
            "We appreciate your effort and encourage you to apply for future openings with us.</p>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": (
            "Hi {{candidate_name}},\n\n"
            "Thank you for your interest in the {{role_title}} role at {{company_name}}.\n"
            "After careful review, we will not be moving forward with your application at this time.\n\n"
            "{{custom_message}}"
        ),
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "custom_message": "We wish you the very best in your career ahead.",
            "contact_email": "support@between.indevs.in",
        },
    },
    {
        "slug": "custom",
        "name": "Custom Recruitment Email",
        "template_type": "custom",
        "subject_template": "Update from {{company_name}} — {{role_title}}",
        "body_html_template": (
            "<p>Hi <strong>{{candidate_name}}</strong>,</p>"
            "<p>{{custom_message}}</p>"
        ),
        "body_text_template": "Hi {{candidate_name}},\n\n{{custom_message}}\n\n— {{company_name}}",
        "available_variables": ALLOWED_TEMPLATE_VARIABLES,
        "default_values": {
            "role_title": "Full Stack Developer Intern",
            "company_name": "Between",
            "location": "Remote",
            "stipend": "₹10,000/month",
            "custom_message": "Thank you for your interest in Between.",
            "contact_email": "support@between.indevs.in",
        },
    },
]

DEFAULT_TEMPLATE_MAP = {t["slug"]: t for t in DEFAULT_EMAIL_TEMPLATES}


def get_delivery_mode() -> str:
    """Report whether the active Django EMAIL_BACKEND is a local mock or live provider."""
    backend = str(getattr(settings, "EMAIL_BACKEND", "") or "").strip().lower()
    if "locmem" in backend or "console" in backend:
        return "local_mock"
    return "live_provider"


def _get_provider_secrets() -> Tuple[str, ...]:
    """Collect configured email provider API keys so errors/logs never leak them."""
    secrets: List[str] = []
    zoho_key = getattr(settings, "ZOHO_CPAAS_API_KEY", "") or ""
    if zoho_key:
        secrets.append(str(zoho_key))
    anymail_cfg = getattr(settings, "ANYMAIL", None)
    if isinstance(anymail_cfg, dict):
        brevo_anymail = anymail_cfg.get("BREVO_API_KEY") or ""
        if brevo_anymail:
            secrets.append(str(brevo_anymail))
    brevo_direct = getattr(settings, "BREVO_API_KEY", "") or ""
    if brevo_direct:
        secrets.append(str(brevo_direct))
    return tuple(dict.fromkeys(secrets))


def _redact_secrets_only(text: str) -> str:
    """Redact configured provider API keys and query tokens while keeping ordinary text intact."""
    cleaned = str(text or "")
    cleaned = _CONTROL_CHAR_RE.sub(" ", cleaned)
    for secret in _get_provider_secrets():
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = redact_tokens_in_text(cleaned)
    return " ".join(cleaned.split())


def _sanitize_provider_error(raw_text: str) -> str:
    """Redact ZOHO_CPAAS_API_KEY, BREVO_API_KEY, auth headers, tokens, and email local parts."""
    cleaned = _redact_secrets_only(raw_text)
    return sanitize_error_text(cleaned)[:255]


def sanitize_template_html(raw_html: str) -> str:
    """Strip executable tags, inline event handlers, and javascript:/data: URLs."""
    cleaned = raw_html or ""
    cleaned = _DANGEROUS_TAG_RE.sub("", cleaned)
    cleaned = _SELF_CLOSING_DANGEROUS_RE.sub("", cleaned)
    cleaned = _EVENT_HANDLER_RE.sub("", cleaned)
    cleaned = _JS_URL_RE.sub(r'\1=\2#\2', cleaned)
    return cleaned


def is_safe_url(url: str) -> bool:
    """Allow only http/https URLs (or blank)."""
    if not url:
        return True
    trimmed = url.strip().lower()
    return trimmed.startswith("https://") or trimmed.startswith("http://")


def redact_tokens_in_text(text: str) -> str:
    """Mask query-string tokens before persisting rendered email HTML/text in audit logs."""
    if not text:
        return ""
    return _TOKEN_PARAM_RE.sub(r"\1[REDACTED]", text)


def _substitute_placeholders(template_str: str, variables: Dict[str, str], escape_html: bool) -> Tuple[str, List[str]]:
    missing: List[str] = []

    def _replace(match):
        key = match.group(1)
        if key not in variables or variables[key] is None or str(variables[key]) == "":
            if key not in missing:
                missing.append(key)
            return ""
        val = str(variables[key])
        if escape_html:
            val = html_escape(val, quote=True)
            if key == "custom_message":
                val = val.replace("\n", "<br/>")
        return val

    rendered = _PLACEHOLDER_RE.sub(_replace, template_str or "")
    return rendered, missing


def ensure_default_templates() -> int:
    """Idempotently seed missing system default templates into EmailTemplate."""
    created_count = 0
    for item in DEFAULT_EMAIL_TEMPLATES:
        _, created = EmailTemplate.objects.get_or_create(
            slug=item["slug"],
            defaults={
                "name": item["name"],
                "template_type": item["template_type"],
                "subject_template": item["subject_template"],
                "body_html_template": item["body_html_template"],
                "body_text_template": item["body_text_template"],
                "available_variables": item["available_variables"],
                "default_values": item["default_values"],
                "is_system_default": True,
                "is_active": True,
                "updated_by": "system",
            },
        )
        if created:
            created_count += 1
    return created_count


def serialize_template(tpl: EmailTemplate) -> dict:
    return {
        "id": str(tpl.id),
        "slug": tpl.slug,
        "name": tpl.name,
        "template_type": tpl.template_type,
        "subject_template": tpl.subject_template,
        "body_html_template": tpl.body_html_template,
        "body_text_template": tpl.body_text_template,
        "available_variables": tpl.available_variables or ALLOWED_TEMPLATE_VARIABLES,
        "default_values": tpl.default_values or {},
        "is_system_default": tpl.is_system_default,
        "is_active": tpl.is_active,
        "updated_by": tpl.updated_by,
        "updated_at": tpl.updated_at.isoformat() if tpl.updated_at else None,
    }


def serialize_email_log(row: RecruitmentEmailLog) -> dict:
    """Serialize a RecruitmentEmailLog without rendered_html or raw provider payloads."""
    return {
        "id": str(row.id),
        "recipient_email": row.recipient_email,
        "recipient_name": row.recipient_name,
        "candidate_id": str(row.candidate_id) if row.candidate_id else None,
        "session_id": str(row.session_id) if row.session_id else None,
        "round_id": str(row.round_id) if row.round_id else None,
        "attempt_id": str(row.attempt_id) if row.attempt_id else None,
        "template_type": row.template_type,
        "template_slug": row.template_slug,
        "subject": row.subject,
        "status": row.status,
        "provider": row.provider,
        "provider_request_id": row.provider_request_id or "",
        "error_summary": row.error_summary or "",
        "metadata": row.metadata if isinstance(row.metadata, dict) else {},
        "sent_by": row.sent_by,
        "is_test_send": row.is_test_send,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def render_recruitment_email(
    subject_template: str,
    body_html_template: str,
    body_text_template: str,
    variables: Dict[str, object],
    badge_text: str = "Recruitment Update",
    cta_label: Optional[str] = None,
    cta_url: Optional[str] = None,
    is_test: bool = False,
) -> Dict[str, object]:
    """Render safe escaped HTML & plain-text email plus missing-variable warnings."""
    safe_vars: Dict[str, str] = {}
    for k, v in (variables or {}).items():
        if re.fullmatch(r"[a-z][a-z0-9_]*", str(k)):
            safe_vars[str(k)] = "" if v is None else str(v).strip()

    safe_vars.setdefault("company_name", "Between")
    safe_vars.setdefault("contact_email", "support@between.indevs.in")

    raw_cta_url = (cta_url or safe_vars.get("action_url") or safe_vars.get("meeting_url") or "").strip()
    if raw_cta_url and not is_safe_url(raw_cta_url):
        raise ValueError("Action URL / Meeting URL must start with http:// or https://")
    safe_vars["action_url"] = raw_cta_url or safe_vars.get("action_url", "")

    sanitized_body_html = sanitize_template_html(body_html_template or "")
    subject, missing_subj = _substitute_placeholders(subject_template or "", safe_vars, escape_html=False)
    subject = " ".join(subject.replace("\r", " ").replace("\n", " ").split())
    if is_test and not subject.startswith("[TEST]"):
        subject = f"[TEST] {subject}"

    body_html, missing_html = _substitute_placeholders(sanitized_body_html, safe_vars, escape_html=True)
    body_text, _ = _substitute_placeholders(body_text_template or "", safe_vars, escape_html=False)

    if not body_text.strip():
        body_text = re.sub(r"<[^>]+>", " ", body_html)
        body_text = " ".join(body_text.split())

    final_cta_text = (cta_label or safe_vars.get("action_label") or "").strip() if raw_cta_url else None
    final_cta_url = html_escape(raw_cta_url, quote=True) if raw_cta_url else None

    full_html = build_between_email_html(
        title=html_escape(safe_vars.get("role_title") or badge_text, quote=True),
        subtitle=html_escape(f"{safe_vars.get('company_name', 'Between')} • {badge_text}", quote=True),
        body_content_html=body_html,
        cta_text=html_escape(final_cta_text, quote=True) if final_cta_text else None,
        cta_url=final_cta_url,
        badge_text=html_escape(badge_text, quote=True),
    )

    missing_vars = sorted(set(missing_subj + missing_html))
    return {
        "subject": subject,
        "html": full_html,
        "text": body_text,
        "missing_variables": missing_vars,
    }


def parse_and_validate_recipients(raw_recipients) -> Dict[str, object]:
    """
    Accepts a list of dicts/strings OR comma/newline-separated string.
    Returns deduplicated valid recipients, skipped duplicates, and invalid entries.
    """
    entries: List[Tuple[str, str]] = []
    if isinstance(raw_recipients, str):
        for line in re.split(r"[\r\n,;]+", raw_recipients):
            item = line.strip()
            if not item:
                continue
            match = re.match(r"^([^<]+)<([^>]+)>$", item)
            if match:
                entries.append((match.group(1).strip().strip('"'), match.group(2).strip()))
            else:
                entries.append(("", item))
    elif isinstance(raw_recipients, list):
        for item in raw_recipients:
            if isinstance(item, dict):
                entries.append(((item.get("name") or "").strip(), (item.get("email") or "").strip()))
            elif isinstance(item, str):
                cleaned = item.strip()
                if not cleaned:
                    continue
                match = re.match(r"^([^<]+)<([^>]+)>$", cleaned)
                if match:
                    entries.append((match.group(1).strip().strip('"'), match.group(2).strip()))
                else:
                    entries.append(("", cleaned))

    valid: List[Dict[str, str]] = []
    seen = set()
    skipped_duplicates: List[str] = []
    invalid: List[Dict[str, str]] = []

    for name, raw_email in entries:
        norm = raw_email.strip().lower()
        if not norm:
            continue
        try:
            validate_email(norm)
        except ValidationError:
            invalid.append({"email": raw_email[:120], "reason": "Invalid email format"})
            continue
        if norm in seen:
            skipped_duplicates.append(norm)
            continue
        seen.add(norm)
        display_name = name or norm.split("@")[0].replace(".", " ").replace("_", " ").title()
        valid.append({"name": display_name[:120], "email": norm})

    return {
        "total_input": len(entries),
        "valid": valid,
        "skipped_duplicates": skipped_duplicates,
        "invalid": invalid,
    }


def _parse_optional_uuid(raw_id, field_name: str) -> Optional[uuid.UUID]:
    if raw_id is None:
        return None
    cleaned = str(raw_id).strip()
    if not cleaned:
        return None
    try:
        return uuid.UUID(cleaned)
    except (ValueError, TypeError, AttributeError):
        raise RecruitmentEmailError(f"Invalid {field_name} UUID.", 400, f"invalid_{field_name}")


def _validate_and_resolve_links(
    *,
    recipient_count: int,
    candidate_id: Optional[str] = None,
    session_id: Optional[str] = None,
    round_id: Optional[str] = None,
    attempt_id: Optional[str] = None,
) -> Tuple[Optional[Candidate], Optional[Session], Optional[SessionRound], Optional[ApplicantRoundAttempt]]:
    """
    Validate that every supplied FK UUID exists and belongs together.
    Never silently links mismatched IDs.
    """
    cand_uuid = _parse_optional_uuid(candidate_id, "candidate_id")
    sess_uuid = _parse_optional_uuid(session_id, "session_id")
    round_uuid = _parse_optional_uuid(round_id, "round_id")
    attempt_uuid = _parse_optional_uuid(attempt_id, "attempt_id")

    if recipient_count > 1 and (cand_uuid or attempt_uuid):
        raise RecruitmentEmailError(
            "candidate_id and attempt_id can only be linked when sending to a single recipient.",
            400,
            "ambiguous_candidate_link",
        )

    candidate_obj: Optional[Candidate] = None
    session_obj: Optional[Session] = None
    round_obj: Optional[SessionRound] = None
    attempt_obj: Optional[ApplicantRoundAttempt] = None

    if cand_uuid:
        candidate_obj = Candidate.objects.select_related("session").filter(id=cand_uuid, deleted_at__isnull=True).first()
        if not candidate_obj:
            raise RecruitmentEmailError("Candidate not found.", 404, "candidate_not_found")

    if sess_uuid:
        session_obj = Session.objects.filter(id=sess_uuid).first()
        if not session_obj:
            raise RecruitmentEmailError("Session not found.", 404, "session_not_found")

    if round_uuid:
        round_obj = SessionRound.objects.select_related("session").filter(id=round_uuid).first()
        if not round_obj:
            raise RecruitmentEmailError("Round not found.", 404, "round_not_found")

    if attempt_uuid:
        attempt_obj = (
            ApplicantRoundAttempt.objects.select_related("candidate", "round", "candidate__session", "round__session")
            .filter(id=attempt_uuid, candidate__deleted_at__isnull=True)
            .first()
        )
        if not attempt_obj:
            raise RecruitmentEmailError("Attempt not found.", 404, "attempt_not_found")

    # Cross-validate all explicitly supplied pairs
    if candidate_obj and session_obj and candidate_obj.session_id != session_obj.id:
        raise RecruitmentEmailError(
            "candidate_id does not belong to the supplied session_id.",
            400,
            "candidate_session_mismatch",
        )
    if round_obj and session_obj and round_obj.session_id != session_obj.id:
        raise RecruitmentEmailError(
            "round_id does not belong to the supplied session_id.",
            400,
            "round_session_mismatch",
        )
    if candidate_obj and round_obj and candidate_obj.session_id != round_obj.session_id:
        raise RecruitmentEmailError(
            "candidate_id and round_id belong to different sessions.",
            400,
            "candidate_round_mismatch",
        )
    if attempt_obj:
        if attempt_obj.candidate.session_id != attempt_obj.round.session_id:
            raise RecruitmentEmailError(
                "attempt_id has inconsistent candidate/round session ownership.",
                400,
                "attempt_integrity_error",
            )
        if candidate_obj and attempt_obj.candidate_id != candidate_obj.id:
            raise RecruitmentEmailError(
                "attempt_id does not belong to the supplied candidate_id.",
                400,
                "attempt_candidate_mismatch",
            )
        if round_obj and attempt_obj.round_id != round_obj.id:
            raise RecruitmentEmailError(
                "attempt_id does not belong to the supplied round_id.",
                400,
                "attempt_round_mismatch",
            )
        if session_obj and attempt_obj.round.session_id != session_obj.id:
            raise RecruitmentEmailError(
                "attempt_id does not belong to the supplied session_id.",
                400,
                "attempt_session_mismatch",
            )

    # Derive consistent parent links only after all supplied IDs pass validation
    if attempt_obj:
        candidate_obj = candidate_obj or attempt_obj.candidate
        round_obj = round_obj or attempt_obj.round
        session_obj = session_obj or attempt_obj.round.session
    elif candidate_obj:
        session_obj = session_obj or candidate_obj.session
    elif round_obj:
        session_obj = session_obj or round_obj.session

    return candidate_obj, session_obj, round_obj, attempt_obj


def _find_idempotent_log(
    *,
    recipient_email: str,
    idempotency_key: str,
) -> Optional[RecruitmentEmailLog]:
    return (
        RecruitmentEmailLog.objects.filter(
            is_test_send=False,
            recipient_email=recipient_email,
            metadata__idempotency_key=idempotency_key,
        )
        .order_by("-created_at")
        .first()
    )


def _find_blocking_unknown_log(
    *,
    recipient_email: str,
    template_slug: str,
    subject: str,
    candidate_obj: Optional[Candidate],
) -> Optional[RecruitmentEmailLog]:
    cutoff = timezone.now() - timedelta(days=UNKNOWN_BLOCK_WINDOW_DAYS)
    qs = RecruitmentEmailLog.objects.filter(
        is_test_send=False,
        status="unknown",
        recipient_email=recipient_email,
        template_slug=template_slug,
        subject=subject[:255],
        created_at__gte=cutoff,
    )
    if candidate_obj is not None:
        qs = qs.filter(candidate_id=candidate_obj.id)
    return qs.order_by("-created_at").first()


def dispatch_recruitment_emails(
    recipients: List[Dict[str, str]],
    template_type: str,
    template_slug: str,
    subject_template: str,
    body_html_template: str,
    body_text_template: str,
    base_variables: Dict[str, object],
    badge_text: str,
    cta_label: Optional[str],
    cta_url: Optional[str],
    sent_by: str,
    is_test_send: bool = False,
    candidate_id: Optional[str] = None,
    session_id: Optional[str] = None,
    round_id: Optional[str] = None,
    attempt_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, object]:
    """
    Dispatch single or bulk recruitment emails with structured outcome reporting.
    Uses email_service.send_email_with_metadata() (preserves Zoho CPaaS / Brevo rollback).
    """
    candidate_obj, session_obj, round_obj, attempt_obj = _validate_and_resolve_links(
        recipient_count=len(recipients),
        candidate_id=candidate_id,
        session_id=session_id,
        round_id=round_id,
        attempt_id=attempt_id,
    )

    provider = (getattr(settings, "EMAIL_PROVIDER", "brevo") or "brevo").strip().lower()
    delivery_mode = get_delivery_mode()
    clean_idem = _redact_secrets_only(idempotency_key or "")[:128] or None

    sent_count = 0
    failed_count = 0
    unknown_count = 0
    blocked_count = 0
    replayed_count = 0
    results = []

    for rec in recipients:
        to_email = str(rec["email"]).strip().lower()
        to_name = rec["name"]
        per_vars = dict(base_variables or {})
        per_vars["candidate_name"] = to_name

        # 1. Idempotency replay protection (non-test sends)
        if not is_test_send and clean_idem:
            existing_log = _find_idempotent_log(
                recipient_email=to_email,
                idempotency_key=clean_idem,
            )
            if existing_log is not None:
                replayed_count += 1
                if existing_log.status == "sent":
                    sent_count += 1
                elif existing_log.status == "unknown":
                    unknown_count += 1
                else:
                    failed_count += 1
                results.append({
                    "log_id": str(existing_log.id),
                    "email": to_email,
                    "name": to_name,
                    "status": existing_log.status,
                    "provider_request_id": existing_log.provider_request_id or "",
                    "error": existing_log.error_summary or "",
                    "idempotent_replay": True,
                })
                continue

        try:
            rendered = render_recruitment_email(
                subject_template=subject_template,
                body_html_template=body_html_template,
                body_text_template=body_text_template,
                variables=per_vars,
                badge_text=badge_text,
                cta_label=cta_label,
                cta_url=cta_url,
                is_test=is_test_send,
            )
        except Exception as exc:
            err_summary = _sanitize_provider_error(str(exc)) or "Failed to render email template"
            log_metadata = {
                "role_title": str(per_vars.get("role_title", ""))[:120],
                "location": str(per_vars.get("location", ""))[:120],
                "stipend": str(per_vars.get("stipend", ""))[:80],
                "delivery_mode": delivery_mode,
            }
            if clean_idem and not is_test_send:
                log_metadata["idempotency_key"] = clean_idem
            log_row = RecruitmentEmailLog.objects.create(
                recipient_email=to_email,
                recipient_name=to_name,
                candidate=candidate_obj,
                session=session_obj,
                round=round_obj,
                attempt=attempt_obj,
                template_type=template_type,
                template_slug=template_slug,
                subject=subject_template[:255],
                rendered_html="",
                status="failed",
                provider=provider,
                provider_request_id="",
                error_summary=err_summary[:255],
                metadata=log_metadata,
                sent_by=sent_by,
                is_test_send=is_test_send,
                created_at=timezone.now(),
            )
            failed_count += 1
            results.append({
                "log_id": str(log_row.id),
                "email": to_email,
                "name": to_name,
                "status": "failed",
                "provider_request_id": "",
                "error": err_summary,
            })
            continue

        # 2. Prevent blind retry of unresolved "unknown" delivery (non-test sends)
        if not is_test_send:
            blocking_log = _find_blocking_unknown_log(
                recipient_email=to_email,
                template_slug=template_slug,
                subject=rendered["subject"],
                candidate_obj=candidate_obj,
            )
            if blocking_log is not None:
                blocked_count += 1
                msg = (
                    f"Blocked: previous send (log {str(blocking_log.id)[:8]}) has unknown delivery status. "
                    "Reconcile it in History before retrying."
                )
                logger.warning(
                    "Recruitment mail blocked due to prior unknown delivery (to=%s, template=%s, log=%s)",
                    mask_email(to_email),
                    template_slug,
                    blocking_log.id,
                )
                results.append({
                    "log_id": str(blocking_log.id),
                    "email": to_email,
                    "name": to_name,
                    "status": "blocked_unknown_delivery",
                    "provider_request_id": blocking_log.provider_request_id or "",
                    "error": msg,
                    "blocked_by_log_id": str(blocking_log.id),
                })
                continue

        # 3. Dispatch using structured metadata helper
        provider_request_id = ""
        actual_provider = provider
        err_summary = ""
        status = "failed"

        try:
            meta = send_email_with_metadata(
                to_email=to_email,
                subject=rendered["subject"],
                html_body=rendered["html"],
                text_body=rendered["text"],
            )
            if not isinstance(meta, dict):
                raise RuntimeError("Email backend returned invalid delivery metadata")
            outcome = str(meta.get("outcome") or "").strip().lower()
            actual_provider = str(meta.get("provider") or provider).strip().lower() or provider
            provider_request_id = _redact_secrets_only(meta.get("provider_request_id") or "")[:128]
            raw_error = meta.get("error") or ""

            if meta.get("ok") and outcome == "sent":
                status = "test" if is_test_send else "sent"
                err_summary = ""
            elif outcome == "unknown":
                status = "unknown"
                err_summary = (
                    _sanitize_provider_error(raw_error)
                    or "Delivery outcome unknown (timeout or ambiguous provider response)."
                )
            else:
                status = "failed"
                err_summary = _sanitize_provider_error(raw_error) or "Email backend returned failure"
        except Exception as exc:
            exc_outcome = getattr(exc, "outcome", None)
            if exc_outcome == "unknown" or (
                isinstance(exc, httpx.TimeoutException)
                and not isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout))
            ):
                status = "unknown"
            else:
                status = "failed"
            provider_request_id = _redact_secrets_only(getattr(exc, "provider_request_id", "") or "")[:128]
            err_summary = _sanitize_provider_error(str(exc)) or "Email backend raised an error"

        log_metadata = {
            "role_title": str(per_vars.get("role_title", ""))[:120],
            "location": str(per_vars.get("location", ""))[:120],
            "stipend": str(per_vars.get("stipend", ""))[:80],
            "delivery_mode": delivery_mode,
        }
        if clean_idem and not is_test_send:
            log_metadata["idempotency_key"] = clean_idem

        log_row = RecruitmentEmailLog.objects.create(
            recipient_email=to_email,
            recipient_name=to_name,
            candidate=candidate_obj,
            session=session_obj,
            round=round_obj,
            attempt=attempt_obj,
            template_type=template_type,
            template_slug=template_slug,
            subject=redact_tokens_in_text(rendered["subject"])[:255],
            rendered_html=redact_tokens_in_text(rendered.get("html", "")),
            status=status,
            provider=actual_provider,
            provider_request_id=provider_request_id,
            error_summary=err_summary[:255],
            metadata=log_metadata,
            sent_by=sent_by,
            is_test_send=is_test_send,
            created_at=timezone.now(),
        )

        if status in ("sent", "test"):
            sent_count += 1
        elif status == "unknown":
            unknown_count += 1
            logger.warning(
                "Recruitment mail outcome unknown (to=%s, template=%s, log=%s): %s",
                mask_email(to_email),
                template_slug,
                log_row.id,
                err_summary,
            )
        else:
            failed_count += 1
            logger.warning(
                "Recruitment mail failed (to=%s, template=%s, log=%s): %s",
                mask_email(to_email),
                template_slug,
                log_row.id,
                err_summary,
            )

        results.append({
            "log_id": str(log_row.id),
            "email": to_email,
            "name": to_name,
            "status": status,
            "provider_request_id": provider_request_id,
            "error": err_summary,
        })

    return {
        "sent_count": sent_count,
        "failed_count": failed_count,
        "unknown_count": unknown_count,
        "blocked_count": blocked_count,
        "replayed_count": replayed_count,
        "provider": provider,
        "delivery_mode": delivery_mode,
        "results": results,
    }


def reconcile_recruitment_email_log(
    log_id: str,
    *,
    resolution: str,
    reason: str,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> dict:
    """
    Explicitly reconcile a RecruitmentEmailLog row whose status is 'unknown'.
    - resolution in {'mark_sent', 'mark_failed_for_retry'}
    - requires len(reason.strip()) >= 5
    - runs inside transaction.atomic() with select_for_update()
    - writes an AdminAuditLog entry ('reconcile_recruitment_email')
    """
    parsed_id = _parse_optional_uuid(log_id, "log_id")
    if parsed_id is None:
        raise RecruitmentEmailError("log_id is required.", 400, "invalid_log_id")

    clean_resolution = str(resolution or "").strip().lower()
    if clean_resolution not in VALID_RECONCILE_RESOLUTIONS:
        raise RecruitmentEmailError(
            "Invalid resolution. Must be 'mark_sent' or 'mark_failed_for_retry'.",
            400,
            "invalid_resolution",
        )

    clean_reason = _redact_secrets_only(reason or "")[:MAX_RECONCILE_REASON_LEN]
    if len(clean_reason.strip()) < MIN_RECONCILE_REASON_LEN:
        raise RecruitmentEmailError(
            f"A reconciliation reason of at least {MIN_RECONCILE_REASON_LEN} characters is required.",
            400,
            "reason_too_short",
        )

    with transaction.atomic():
        log_row = (
            RecruitmentEmailLog.objects.select_for_update()
            .filter(id=parsed_id)
            .first()
        )
        if log_row is None:
            raise RecruitmentEmailError("Recruitment email log not found.", 404, "log_not_found")

        if log_row.status != "unknown":
            raise RecruitmentEmailError(
                f"Only emails with status 'unknown' can be reconciled (current status: '{log_row.status}').",
                409,
                "invalid_log_status",
            )

        now = timezone.now()
        new_status = "sent" if clean_resolution == "mark_sent" else "failed"

        meta = dict(log_row.metadata) if isinstance(log_row.metadata, dict) else {}
        reconciliations = list(meta.get("reconciliations") or [])
        reconciliations.append({
            "resolution": clean_resolution,
            "previous_status": "unknown",
            "new_status": new_status,
            "reason": clean_reason,
            "reconciled_by": actor_email or "unknown",
            "reconciled_role": actor_role or "hiring_manager",
            "reconciled_at": now.isoformat(),
        })
        meta["reconciliations"] = reconciliations

        log_row.status = new_status
        if new_status == "sent":
            log_row.error_summary = ""
        else:
            log_row.error_summary = f"Reconciled as failed for retry: {clean_reason}"[:255]
        log_row.metadata = meta
        log_row.save(update_fields=["status", "error_summary", "metadata"])

        AdminAuditLog.objects.create(
            admin_email=actor_email or "unknown",
            admin_role=actor_role or "hiring_manager",
            action="reconcile_recruitment_email",
            target_type="recruitment_email_log",
            target_id=str(log_row.id),
            details={
                "previous_status": "unknown",
                "new_status": new_status,
                "resolution": clean_resolution,
                "reason": clean_reason,
                "recipient_hint": mask_email(log_row.recipient_email),
                "template_slug": log_row.template_slug,
            },
            ip_address=(ip_address or "")[:45],
        )

        return serialize_email_log(log_row)
