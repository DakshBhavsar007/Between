"""
Private document authorization, HMAC-signed URLs, and path containment helpers.

Migration-free local-disk protection layer:
- Private documents (resumes, offer letters, exports, candidate photos) are NEVER
  served unauthenticated from /uploads/ or /photos/.
- Access requires either:
  1. A short-lived HMAC-SHA256 signed URL bound to (doc_kind, record_id, exp), OR
  2. Live authenticated credentials (JWT or secret API key) verified against
     strict record ownership (seeker owner, session company owner, or admin).
- Note: On ephemeral local filesystems (e.g. Render free tier), files written
  to UPLOAD_DIR do not survive restarts. Durable production isolation requires
  private object storage (e.g. Cloudflare R2 / S3) with presigned URLs.
"""

import base64
import binascii
import hashlib
import hmac
import os
import time
import uuid
from typing import Optional, Set

MAX_BRANDING_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MiB decoded cap

_BRANDING_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_ALLOWED_BRANDING_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


def detect_branding_image_mime(raw_bytes: Optional[bytes]) -> Optional[str]:
    """Detect PNG, JPEG, or WEBP strictly from file magic bytes (never trusts extension)."""
    if not raw_bytes or not isinstance(raw_bytes, (bytes, bytearray)):
        return None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_branding_image_bytes(
    raw_bytes: Optional[bytes],
    claimed_ext: str,
    max_bytes: int = MAX_BRANDING_IMAGE_BYTES,
) -> Optional[str]:
    """Validate size cap and ensure detected magic bytes match claimed image extension."""
    if not raw_bytes or not isinstance(raw_bytes, (bytes, bytearray)):
        return None
    if len(raw_bytes) > max_bytes:
        return None
    expected_mime = _BRANDING_EXT_TO_MIME.get((claimed_ext or "").lower())
    if not expected_mime:
        return None
    detected = detect_branding_image_mime(raw_bytes)
    if detected != expected_mime:
        return None
    return detected


def decode_and_validate_base64_image(
    data_uri: Optional[str],
    max_bytes: int = MAX_BRANDING_IMAGE_BYTES,
) -> Optional[tuple[bytes, str]]:
    """Strictly decode & verify a data:image/*;base64,... branding image URI.

    Enforces:
    - Allowed MIME header (`image/png`, `image/jpeg`, `image/jpg`, `image/webp`).
    - Pre-decode raw size cap and post-decode byte cap (`max_bytes`).
    - Strict base64 decoding (`validate=True`).
    - Magic-byte file signature matching the declared MIME type.
    """
    if not data_uri or not isinstance(data_uri, str):
        return None
    # Pre-split/pre-strip cap prevents allocating oversized copies for crafted payloads
    max_b64_len = ((max_bytes + 2) // 3) * 4 + 4
    if len(data_uri) > max_b64_len + 64:
        return None
    if ";base64," not in data_uri or not data_uri.lower().startswith("data:image/"):
        return None

    header, b64_data = data_uri.split(";base64,", 1)
    claimed_mime = header[5:].strip().lower()
    if claimed_mime == "image/jpg":
        claimed_mime = "image/jpeg"
    if claimed_mime not in _ALLOWED_BRANDING_MIMES:
        return None

    b64_compact = b64_data.strip()
    if not b64_compact or len(b64_compact) > max_b64_len:
        return None

    try:
        raw_bytes = base64.b64decode(b64_compact, validate=True)
    except (binascii.Error, ValueError):
        return None

    if not raw_bytes or len(raw_bytes) > max_bytes:
        return None
    detected_mime = detect_branding_image_mime(raw_bytes)
    if detected_mime != claimed_mime:
        return None
    return raw_bytes, detected_mime

ALLOWED_DOC_KINDS = frozenset({
    "offer_letter",
    "candidate_resume",
    "candidate_photo",
    "seeker_resume",
    "seeker_export",
})

DOC_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".txt"})
OFFER_LETTER_EXTENSIONS = DOC_EXTENSIONS | frozenset({".png", ".jpg", ".jpeg"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})

_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".txt": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

DEFAULT_DOC_URL_TTL_SECONDS = 900  # 15 minutes
MIN_DOC_URL_TTL_SECONDS = 60
MAX_DOC_URL_TTL_SECONDS = 3600
MAX_FUTURE_EXP_SKEW_SECONDS = 86400


def _get_signing_key() -> bytes:
    """Derive a domain-separated HMAC key from JWT_SECRET (fails closed if unset)."""
    from api.decorators import _get_required_jwt_secret

    raw_secret = _get_required_jwt_secret()
    return hashlib.sha256(b"between:private-doc:v1:" + raw_secret.encode("utf-8")).digest()


def _clamp_ttl(ttl_seconds: Optional[int] = None) -> int:
    if ttl_seconds is None:
        raw = (os.getenv("PRIVATE_DOC_URL_TTL_SECONDS") or "").strip()
        try:
            ttl_seconds = int(raw) if raw else DEFAULT_DOC_URL_TTL_SECONDS
        except ValueError:
            ttl_seconds = DEFAULT_DOC_URL_TTL_SECONDS
    return max(MIN_DOC_URL_TTL_SECONDS, min(MAX_DOC_URL_TTL_SECONDS, int(ttl_seconds)))


def build_signed_document_url(
    doc_kind: str,
    record_id,
    ttl_seconds: Optional[int] = None,
) -> Optional[str]:
    """Build a short-lived relative HMAC-signed download URL."""
    if doc_kind not in ALLOWED_DOC_KINDS or not record_id:
        return None
    try:
        norm_id = str(uuid.UUID(str(record_id)))
    except (ValueError, TypeError, AttributeError):
        return None

    ttl = _clamp_ttl(ttl_seconds)
    exp = int(time.time()) + ttl
    msg = f"{doc_kind}|{norm_id}|{exp}".encode("utf-8")
    sig = hmac.new(_get_signing_key(), msg, hashlib.sha256).hexdigest()
    return f"/api/v1/documents/{doc_kind}/{norm_id}?exp={exp}&sig={sig}"


def verify_signed_document_token(
    doc_kind: str,
    record_id: str,
    exp_raw: Optional[str],
    sig_raw: Optional[str],
) -> tuple[bool, str]:
    """Verify HMAC signature and expiry for a private document URL.

    Returns (is_valid, reason_code).
    """
    if doc_kind not in ALLOWED_DOC_KINDS:
        return False, "invalid_kind"
    if not exp_raw or not sig_raw:
        return False, "missing"
    if not isinstance(sig_raw, str) or not isinstance(exp_raw, str):
        return False, "invalid"

    try:
        norm_id = str(uuid.UUID(str(record_id)))
        exp = int(exp_raw.strip())
    except (ValueError, TypeError, AttributeError):
        return False, "invalid"

    now = int(time.time())
    if exp < now:
        return False, "expired"
    if exp > now + MAX_FUTURE_EXP_SKEW_SECONDS:
        return False, "invalid_expiry"

    msg = f"{doc_kind}|{norm_id}|{exp}".encode("utf-8")
    expected = hmac.new(_get_signing_key(), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig_raw.strip().lower()):
        return False, "invalid_signature"
    return True, "ok"


def resolve_contained_path(
    raw_path: Optional[str],
    root_dir: str,
    allowed_extensions: Optional[Set[str]] = None,
) -> Optional[str]:
    """Resolve raw_path safely inside root_dir, blocking traversal and symlinks."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    if "\x00" in raw_path or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_path):
        return None

    # Reject explicit '..' path components before normalization
    normalized_slashes = raw_path.replace("\\", "/")
    if any(part == ".." for part in normalized_slashes.split("/")):
        return None

    try:
        real_root = os.path.realpath(os.path.abspath(root_dir))
        candidate = raw_path if os.path.isabs(raw_path) else os.path.join(real_root, raw_path)
        real_target = os.path.realpath(os.path.abspath(candidate))
        if os.path.commonpath([real_root, real_target]) != real_root:
            return None
        if real_target == real_root:
            return None
    except (ValueError, OSError):
        return None

    if allowed_extensions is not None:
        ext = os.path.splitext(real_target)[1].lower()
        if ext not in allowed_extensions:
            return None
    return real_target


def sanitize_download_filename(raw_path: str, fallback: str = "document.pdf") -> str:
    """Produce a safe ASCII basename suitable for Content-Disposition."""
    base = os.path.basename(str(raw_path or "").replace("\\", "/")).strip()
    if not base:
        base = fallback
    # Strip quotes, semicolons, control characters, and non-ASCII
    cleaned = "".join(
        ch if (32 <= ord(ch) < 127 and ch not in ('"', "'", ";", "/", "\\")) else "_"
        for ch in base
    )
    return (cleaned[:120] or fallback)


def get_safe_content_type(file_path: str) -> str:
    ext = os.path.splitext(str(file_path or ""))[1].lower()
    return _CONTENT_TYPES.get(ext, "application/octet-stream")


def safe_upload_filename(raw_name: Optional[str], fallback: str = "file") -> str:
    """Sanitize an uploaded filename to a safe basename without traversal chars."""
    base = os.path.basename(str(raw_name or "").replace("\\", "/")).strip()
    if not base or base in (".", ".."):
        return fallback
    cleaned = "".join(
        ch if (32 <= ord(ch) < 127 and ch not in ('"', "'", ";", "/", "\\", ":", "*", "?", "<", ">", "|")) else "_"
        for ch in base
    )
    return cleaned[:150] or fallback
