"""
Zoho CPaaS / ZeptoMail HTTPS Email Backend for Django
─────────────────────────────────────────────────────
Sends transactional emails via Zoho CPaaS REST API over HTTPS (port 443),
compatible with Render Free tier where outbound SMTP ports (25/465/587) are blocked.

Verified India endpoint:
    POST https://cpaas.zoho.in/v1.1/email
    Authorization: Zoho-enczapikey <ZOHO_CPAAS_API_KEY>

Security guarantees:
- Credentials are read strictly from Django settings / environment variables.
- Never logs Authorization headers, API tokens, subjects (which may contain OTPs),
  email bodies, or raw recipient local parts.
- Enforces HTTPS endpoints and explicit request timeouts.
"""

from email.utils import parseaddr
import logging
import os
import re
from typing import Iterable, List, Optional, Tuple

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
import httpx

logger = logging.getLogger(__name__)

DEFAULT_ZOHO_CPAAS_API_URL = "https://cpaas.zoho.in/v1.1/email"
DEFAULT_ZOHO_CPAAS_TIMEOUT = 15.0
AUTH_PREFIX = "Zoho-enczapikey"

_AUTH_TOKEN_RE = re.compile(
    r"(?i)(zoho-enczapikey\s+|bearer\s+|api[-_]?key\s*[:=]\s*)\S+"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


class ZohoCPaaSError(RuntimeError):
    """Raised when Zoho CPaaS email delivery fails and fail_silently is False."""


def mask_email(address: str) -> str:
    """Mask an email address local part for safe logging (e.g. '***@domain.com')."""
    _, parsed = parseaddr(address or "")
    if "@" not in parsed:
        return "***"
    _, domain = parsed.rsplit("@", 1)
    domain = domain.strip().lower()
    return f"***@{domain}" if domain else "***"


def sanitize_error_text(text: str, api_key: str = "") -> str:
    """Redact credentials, authorization tokens, and email local parts from error text."""
    sanitized = str(text or "")
    if api_key:
        sanitized = sanitized.replace(api_key, "[REDACTED]")
    sanitized = _AUTH_TOKEN_RE.sub(r"\1[REDACTED]", sanitized)
    sanitized = _EMAIL_RE.sub(r"***@\1", sanitized)
    sanitized = " ".join(sanitized.split())
    if len(sanitized) > 200:
        sanitized = sanitized[:197] + "..."
    return sanitized


def _normalize_api_key(raw_key: Optional[str]) -> str:
    key = (raw_key or "").strip()
    if key.lower().startswith(f"{AUTH_PREFIX.lower()} "):
        key = key[len(AUTH_PREFIX) :].strip()
    return key


def _format_address_entry(raw_address: str) -> Optional[dict]:
    name, addr = parseaddr(raw_address or "")
    addr = addr.strip()
    if not addr or "@" not in addr:
        return None
    entry = {"address": addr}
    name = name.strip()
    if name:
        entry["name"] = name
    return entry


def _format_recipient_list(addresses: Optional[Iterable[str]]) -> List[dict]:
    if not addresses:
        return []
    recipients: List[dict] = []
    for raw in addresses:
        entry = _format_address_entry(raw)
        if entry:
            recipients.append({"email_address": entry})
    return recipients


def _extract_bodies(message) -> Tuple[str, str]:
    """Return (text_body, html_body) from EmailMessage or EmailMultiAlternatives."""
    body = getattr(message, "body", "") or ""
    subtype = getattr(message, "content_subtype", "plain")
    if subtype == "html":
        text_body, html_body = "", body
    else:
        text_body, html_body = body, ""

    for content, mimetype in getattr(message, "alternatives", []) or []:
        mime = (mimetype or "").lower()
        if mime == "text/html" and not html_body:
            html_body = content or ""
        elif mime == "text/plain" and not text_body:
            text_body = content or ""

    return text_body, html_body


def _extract_error_summary(response: httpx.Response, api_key: str) -> str:
    """Extract sanitized error metadata from a Zoho CPaaS error response."""
    try:
        data = response.json()
    except ValueError:
        return "Non-JSON error response"

    if not isinstance(data, dict):
        return "Unexpected error response format"

    err = data.get("error")
    if isinstance(err, dict):
        parts = []
        code = err.get("code")
        msg = err.get("message")
        if code:
            parts.append(f"code={sanitize_error_text(str(code), api_key)}")
        if msg:
            parts.append(sanitize_error_text(str(msg), api_key))
        if parts:
            return "; ".join(parts)

    msg = data.get("message")
    if msg:
        return sanitize_error_text(str(msg), api_key)

    return "Request rejected by API"


class ZohoCPaaSEmailBackend(BaseEmailBackend):
    """Django email backend delivering via Zoho CPaaS / ZeptoMail REST API."""

    def __init__(
        self,
        fail_silently: bool = False,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        timeout: Optional[float] = None,
        **kwargs,
    ):
        super().__init__(fail_silently=fail_silently, **kwargs)

        raw_key = api_key
        if raw_key is None:
            raw_key = getattr(settings, "ZOHO_CPAAS_API_KEY", None)
        if not raw_key:
            raw_key = os.getenv("ZOHO_CPAAS_API_KEY", "")
        self.api_key = _normalize_api_key(raw_key)

        raw_url = api_url
        if raw_url is None:
            raw_url = getattr(settings, "ZOHO_CPAAS_API_URL", None)
        if not raw_url:
            raw_url = os.getenv("ZOHO_CPAAS_API_URL", DEFAULT_ZOHO_CPAAS_API_URL)
        self.api_url = str(raw_url).strip()
        if not self.api_url.startswith("https://"):
            raise ValueError("ZOHO_CPAAS_API_URL must use HTTPS.")

        raw_timeout = timeout
        if raw_timeout is None:
            raw_timeout = getattr(settings, "ZOHO_CPAAS_TIMEOUT", DEFAULT_ZOHO_CPAAS_TIMEOUT)
        parsed_timeout = float(raw_timeout)
        if parsed_timeout <= 0:
            raise ValueError("ZOHO_CPAAS_TIMEOUT must be greater than zero.")
        self.timeout = parsed_timeout

    def _build_payload(self, message) -> Optional[dict]:
        from_raw = getattr(message, "from_email", None) or getattr(settings, "DEFAULT_FROM_EMAIL", "")
        from_entry = _format_address_entry(from_raw)
        if not from_entry:
            raise ValueError("A valid sender email address is required.")

        to_list = _format_recipient_list(getattr(message, "to", None))
        if not to_list:
            return None

        payload = {
            "from": from_entry,
            "to": to_list,
            "subject": getattr(message, "subject", "") or "",
        }

        cc_list = _format_recipient_list(getattr(message, "cc", None))
        if cc_list:
            payload["cc"] = cc_list

        bcc_list = _format_recipient_list(getattr(message, "bcc", None))
        if bcc_list:
            payload["bcc"] = bcc_list

        reply_to_entries = []
        for raw_reply in getattr(message, "reply_to", None) or []:
            entry = _format_address_entry(raw_reply)
            if entry:
                reply_to_entries.append(entry)
        if reply_to_entries:
            payload["reply_to"] = reply_to_entries

        text_body, html_body = _extract_bodies(message)
        if html_body:
            payload["htmlbody"] = html_body
        if text_body:
            payload["textbody"] = text_body
        if not html_body and not text_body:
            payload["textbody"] = ""

        attachments = getattr(message, "attachments", None) or []
        if attachments:
            logger.warning(
                "Zoho CPaaS backend skipped %d attachment(s); attachments are not yet supported.",
                len(attachments),
            )

        return payload

    def _handle_failure(self, err_msg: str) -> None:
        safe_msg = sanitize_error_text(err_msg, self.api_key)
        logger.error("%s", safe_msg)
        if not self.fail_silently:
            raise ZohoCPaaSError(safe_msg) from None

    def send_messages(self, email_messages) -> int:
        if not email_messages:
            return 0

        if not self.api_key:
            self._handle_failure("Zoho CPaaS email aborted: ZOHO_CPAAS_API_KEY is not configured.")
            return 0

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"{AUTH_PREFIX} {self.api_key}",
        }

        sent_count = 0
        with httpx.Client(timeout=self.timeout) as client:
            for message in email_messages:
                try:
                    payload = self._build_payload(message)
                except ValueError as exc:
                    self._handle_failure(f"Zoho CPaaS invalid email message: {exc}")
                    continue

                if payload is None:
                    logger.warning("Zoho CPaaS skipped message with no valid recipients.")
                    continue

                recipient_count = (
                    len(payload["to"])
                    + len(payload.get("cc", []))
                    + len(payload.get("bcc", []))
                )
                recipient_hint = mask_email(payload["to"][0]["email_address"]["address"])

                try:
                    response = client.post(self.api_url, headers=headers, json=payload)
                except httpx.TimeoutException:
                    self._handle_failure(
                        f"Zoho CPaaS request timed out after {self.timeout}s (to={recipient_hint})."
                    )
                    continue
                except httpx.RequestError as exc:
                    self._handle_failure(
                        f"Zoho CPaaS network error ({type(exc).__name__}) (to={recipient_hint})."
                    )
                    continue

                status_code = response.status_code
                if 200 <= status_code < 300:
                    sent_count += 1
                    request_id = ""
                    try:
                        body_json = response.json()
                        if isinstance(body_json, dict) and body_json.get("request_id"):
                            request_id = sanitize_error_text(str(body_json["request_id"]), self.api_key)
                    except ValueError:
                        request_id = ""
                    logger.info(
                        "Zoho CPaaS email accepted (status=%s, recipients=%d, to=%s, request_id=%s)",
                        status_code,
                        recipient_count,
                        recipient_hint,
                        request_id or "n/a",
                    )
                elif status_code in (401, 403):
                    summary = _extract_error_summary(response, self.api_key)
                    self._handle_failure(
                        f"Zoho CPaaS authentication failed (HTTP {status_code}): {summary}"
                    )
                else:
                    summary = _extract_error_summary(response, self.api_key)
                    self._handle_failure(
                        f"Zoho CPaaS API error (HTTP {status_code}, to={recipient_hint}): {summary}"
                    )

        return sent_count
