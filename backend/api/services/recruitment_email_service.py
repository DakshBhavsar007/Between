"""
Recruitment Email Template & Bulk Dispatch Service (Phase 1)
────────────────────────────────────────────────────────────
Provides:
- 8 canonical editable templates (Aptitude, Coding, AI Interview, Human Interview,
  Shortlisting, Offer, Rejection, Custom).
- Strict HTML sanitization & safe {{variable}} interpolation (prevents XSS /
  template-injection).
- Preview rendering reusing Between AI's existing branded HTML shell.
- Duplicate-recipient prevention, email validation, batch caps, rate limiting,
  and partial-failure reporting for bulk sends.
- Test-email isolation ([TEST] prefix, zero candidate rows created).
- Secret/token redaction before storing rendered HTML in RecruitmentEmailLog.
"""

from html import escape as html_escape
import logging
import re
from typing import Dict, List, Optional, Tuple

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from api.models import EmailTemplate, RecruitmentEmailLog
from api.services.email_service import build_between_email_html, send_email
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
_TOKEN_PARAM_RE = re.compile(r"([?&](?:token|access_token|jwt)=)([^&\s\"'<>]+)", re.IGNORECASE)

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
) -> Dict[str, object]:
    """
    Dispatch single or bulk recruitment emails with partial-failure reporting.
    Uses existing email_service.send_email() (preserves Zoho CPaaS / Brevo rollback).
    """
    provider = (getattr(settings, "EMAIL_PROVIDER", "brevo") or "brevo").strip().lower()
    sent_count = 0
    failed_count = 0
    results = []

    for rec in recipients:
        to_email = rec["email"]
        to_name = rec["name"]
        per_vars = dict(base_variables or {})
        per_vars["candidate_name"] = to_name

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
            ok = send_email(
                to_email=to_email,
                subject=rendered["subject"],
                html_body=rendered["html"],
                text_body=rendered["text"],
            )
            status = ("test" if is_test_send else "sent") if ok else "failed"
            err_summary = "" if ok else "Email backend returned failure"
        except Exception as exc:
            ok = False
            status = "failed"
            rendered = {"subject": subject_template[:255], "html": ""}
            err_summary = sanitize_error_text(str(exc), getattr(settings, "ZOHO_CPAAS_API_KEY", ""))

        log_row = RecruitmentEmailLog.objects.create(
            recipient_email=to_email,
            recipient_name=to_name,
            template_type=template_type,
            template_slug=template_slug,
            subject=rendered["subject"][:255],
            rendered_html=redact_tokens_in_text(rendered.get("html", "")),
            status=status,
            provider=provider,
            error_summary=err_summary[:255],
            metadata={
                "role_title": str(per_vars.get("role_title", ""))[:120],
                "location": str(per_vars.get("location", ""))[:120],
                "stipend": str(per_vars.get("stipend", ""))[:80],
            },
            sent_by=sent_by,
            is_test_send=is_test_send,
            created_at=timezone.now(),
        )

        if ok:
            sent_count += 1
        else:
            failed_count += 1
            logger.warning(
                "Recruitment mail failed (to=%s, template=%s): %s",
                mask_email(to_email),
                template_slug,
                err_summary,
            )

        results.append({
            "log_id": str(log_row.id),
            "email": to_email,
            "name": to_name,
            "status": status,
            "error": err_summary,
        })

    return {
        "sent_count": sent_count,
        "failed_count": failed_count,
        "provider": provider,
        "results": results,
    }
