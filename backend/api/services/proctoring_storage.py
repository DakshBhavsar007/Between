"""
Phase 3K Proctoring Evidence Storage, Validation & Signed Playback URLs
───────────────────────────────────────────────────────────────────────
Private, modular object storage abstraction for continuous proctoring chunks:
- Strict magic-byte container validation (never trusts client MIME or filename).
- Cryptographically unguessable, UUID-validated object keys (no path traversal).
- Adapters:
  - R2ProctoringStorage (Cloudflare R2 private S3-compatible bucket; lazy boto3;
    zero live network calls during init/status; honestly reports verified_live=False).
  - LocalPrivateProctoringStorage (isolated outside UPLOAD_DIR / PHOTO_DIR with
    component-wise symlink blocking, normcase containment, atomic temp writes,
    and single-open O_NOFOLLOW reads; gated in get_proctoring_storage() unless
    PROCTORING_ALLOW_LOCAL_DEV_STORAGE=True or DEBUG=True).
  - InMemoryProctoringStorage (thread-safe adapter for unit/integration tests).
  - UnconfiguredProctoringStorage (safe fail-closed fallback).
- Short-lived HMAC-SHA256 signed playback URLs bound to
  (chunk_id, recording_id, media_kind, exp) — never exposes storage creds or keys.
"""

from abc import ABC, abstractmethod
import base64
import hashlib
import hmac
import importlib.util
import io
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from typing import BinaryIO, Dict, List, Optional, Tuple
import uuid

from django.conf import settings


class StorageNotConfiguredError(Exception):
    """Raised when a proctoring storage backend or signing secret is unavailable."""


class StorageValidationError(Exception):
    """Raised when an object key, path, identifier, or media payload fails validation."""


ALLOWED_MEDIA_MIMES: Dict[str, Dict[str, str]] = {
    "video": {
        "video/webm": ".webm",
        "video/mp4": ".mp4",
    },
    "audio": {
        "audio/webm": ".webm",
        "audio/ogg": ".ogg",
        "audio/mp4": ".m4a",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
    },
}

_ALLOWED_MEDIA_KINDS = frozenset({"video", "audio"})
_ALLOWED_EXTENSIONS = frozenset({".webm", ".mp4", ".ogg", ".m4a", ".wav"})
_MAX_CHUNK_INDEX = 10000
DEFAULT_SIGNED_URL_TTL_SECONDS = 600
HARD_MAX_SIGNED_URL_TTL_SECONDS = 3600
_EXPIRY_CLOCK_SKEW_SECONDS = 60
DEFAULT_MAX_CHUNK_BYTES = 10 * 1024 * 1024

_OBJECT_KEY_RE = re.compile(
    r"^proctoring/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"(video|audio)/"
    r"chunk_[0-9]{6}_[0-9a-f]{12}\.(webm|mp4|ogg|m4a|wav)$"
)

_R2_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _normalize_uuid(value, label: str = "id") -> str:
    try:
        if value is None or isinstance(value, bool):
            raise ValueError("empty")
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, TypeError, AttributeError) as exc:
        raise StorageValidationError(f"Invalid UUID for {label}.") from exc


def _normalize_media_kind(media_kind: object) -> str:
    if not isinstance(media_kind, str):
        raise StorageValidationError("Invalid media_kind.")
    norm = media_kind.strip().lower()
    if norm not in _ALLOWED_MEDIA_KINDS:
        raise StorageValidationError("media_kind must be 'video' or 'audio'.")
    return norm


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _configured_ttl_cap() -> int:
    try:
        configured = int(getattr(settings, "PROCTORING_SIGNED_URL_TTL_SECONDS", DEFAULT_SIGNED_URL_TTL_SECONDS))
    except (ValueError, TypeError):
        configured = DEFAULT_SIGNED_URL_TTL_SECONDS
    return max(1, min(HARD_MAX_SIGNED_URL_TTL_SECONDS, configured))


def _clamp_ttl(ttl_seconds: Optional[int] = None) -> int:
    cap = _configured_ttl_cap()
    if ttl_seconds is None:
        return cap
    if isinstance(ttl_seconds, bool):
        raise StorageValidationError("Invalid TTL value.")
    try:
        parsed = int(ttl_seconds)
    except (ValueError, TypeError) as exc:
        raise StorageValidationError("Invalid TTL value.") from exc
    return max(1, min(cap, parsed))


def compute_sha256(raw_bytes: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of raw_bytes."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise StorageValidationError("Payload must be bytes.")
    return hashlib.sha256(raw_bytes).hexdigest()


def verify_chunk_sha256(raw_bytes: bytes, expected_hex: str) -> bool:
    """Verify media chunk SHA-256 digest in constant time using hmac.compare_digest."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        return False
    if not isinstance(expected_hex, str):
        return False
    expected_norm = expected_hex.strip().lower()
    if not _HEX64_RE.fullmatch(expected_norm):
        return False
    actual_hex = compute_sha256(bytes(raw_bytes))
    return hmac.compare_digest(actual_hex, expected_norm)


def detect_media_container_mime(raw_bytes: bytes, media_kind: str) -> Optional[str]:
    """Detect allowed video/audio container MIME strictly from magic bytes."""
    if not raw_bytes or not isinstance(raw_bytes, (bytes, bytearray)):
        return None
    if not isinstance(media_kind, str):
        return None
    kind = media_kind.strip().lower()
    if kind not in _ALLOWED_MEDIA_KINDS:
        return None

    head = bytes(raw_bytes[:12])
    # WebM (Matroska / EBML header)
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm" if kind == "video" else "audio/webm"
    # MP4 / M4A (ISO BMFF 'ftyp' box at offset 4)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "video/mp4" if kind == "video" else "audio/mp4"
    # OGG (audio only)
    if kind == "audio" and head.startswith(b"OggS"):
        return "audio/ogg"
    # WAV (RIFF....WAVE, audio only)
    if kind == "audio" and len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    return None


def validate_media_chunk(
    raw_bytes: bytes,
    media_kind: str,
    declared_mime: str,
    max_bytes: Optional[int] = None,
) -> Tuple[bool, Optional[str], Optional[str], Optional[str]]:
    """
    Validate a media chunk strictly against media_kind, byte cap, declared MIME,
    and container magic-byte signature.

    Returns (ok, canonical_mime, extension, error_message).
    """
    if not isinstance(media_kind, str):
        return False, None, None, "Invalid media kind."
    kind = media_kind.strip().lower()
    if kind not in _ALLOWED_MEDIA_KINDS:
        return False, None, None, "Unsupported media kind. Expected 'video' or 'audio'."

    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        return False, None, None, "Media chunk payload is empty or invalid."

    if max_bytes is None:
        try:
            limit = int(getattr(settings, "PROCTORING_MAX_CHUNK_BYTES", DEFAULT_MAX_CHUNK_BYTES))
        except (ValueError, TypeError):
            limit = DEFAULT_MAX_CHUNK_BYTES
    else:
        if isinstance(max_bytes, bool):
            return False, None, None, "Invalid chunk size limit."
        try:
            limit = int(max_bytes)
        except (ValueError, TypeError):
            return False, None, None, "Invalid chunk size limit."

    if limit <= 0:
        return False, None, None, "Chunk size limit must be positive."
    if len(raw_bytes) > limit:
        return False, None, None, f"Media chunk exceeds maximum allowed size of {limit} bytes."

    if not isinstance(declared_mime, str) or not declared_mime.strip() or _has_control_chars(declared_mime):
        return False, None, None, "Declared MIME type is missing or invalid."

    declared_base = declared_mime.split(";", 1)[0].strip().lower()
    allowed_map = ALLOWED_MEDIA_MIMES[kind]
    if declared_base not in allowed_map:
        return False, None, None, f"Declared MIME type '{declared_base}' is not allowed for {kind}."

    detected_mime = detect_media_container_mime(raw_bytes, kind)
    if detected_mime is None:
        return False, None, None, "Unsupported or unrecognized media container signature."

    declared_norm = "audio/wav" if declared_base == "audio/x-wav" else declared_base
    if detected_mime != declared_norm:
        return (
            False,
            None,
            None,
            f"Media container signature '{detected_mime}' does not match declared MIME '{declared_norm}'.",
        )

    return True, detected_mime, allowed_map[declared_base], None


def _validate_object_key(object_key: str) -> str:
    """Strictly validate a proctoring object key and reject traversal/injection."""
    if not isinstance(object_key, str) or not object_key:
        raise StorageValidationError("Invalid proctoring object key.")
    if "\x00" in object_key or _has_control_chars(object_key):
        raise StorageValidationError("Invalid proctoring object key.")
    if object_key.startswith("/") or "\\" in object_key or ".." in object_key:
        raise StorageValidationError("Invalid proctoring object key.")
    if not _OBJECT_KEY_RE.fullmatch(object_key):
        raise StorageValidationError("Proctoring object key does not match allowed format.")
    return object_key


def build_chunk_object_key(
    session_id,
    candidate_id,
    attempt_id,
    media_kind: str,
    chunk_index: int,
    ext: str,
) -> str:
    """Build an unguessable, validated object key for a proctoring media chunk."""
    session_uuid = _normalize_uuid(session_id, "session_id")
    candidate_uuid = _normalize_uuid(candidate_id, "candidate_id")
    attempt_uuid = _normalize_uuid(attempt_id, "attempt_id")
    kind = _normalize_media_kind(media_kind)

    if isinstance(chunk_index, bool) or not isinstance(chunk_index, int):
        raise StorageValidationError("chunk_index must be an integer.")
    if chunk_index < 0 or chunk_index > _MAX_CHUNK_INDEX:
        raise StorageValidationError(f"chunk_index must be between 0 and {_MAX_CHUNK_INDEX}.")

    if not isinstance(ext, str):
        raise StorageValidationError("Invalid file extension.")
    norm_ext = ext.strip().lower()
    if norm_ext not in _ALLOWED_EXTENSIONS:
        raise StorageValidationError(f"Unsupported chunk extension '{norm_ext}'.")

    rand = secrets.token_hex(6)
    key = f"proctoring/{session_uuid}/{candidate_uuid}/{attempt_uuid}/{kind}/chunk_{chunk_index:06d}_{rand}{norm_ext}"
    return _validate_object_key(key)


class ProctoringStorageBackend(ABC):
    """Abstract interface for private proctoring chunk storage backends."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """Short backend identifier ('r2', 'local_dev', 'memory', 'none')."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when the backend has all required local configuration."""

    @abstractmethod
    def status_dict(self) -> Dict[str, object]:
        """Return non-secret readiness status metadata (never makes live network calls)."""

    @abstractmethod
    def put_chunk(self, object_key: str, raw_bytes: bytes, content_type: str) -> Dict[str, object]:
        """Persist a validated media chunk under object_key."""

    @abstractmethod
    def open_chunk(self, object_key: str) -> Tuple[BinaryIO, int]:
        """Open a stored media chunk for reading; returns (file_like, size_bytes)."""

    @abstractmethod
    def delete_object(self, object_key: str) -> bool:
        """Idempotently delete object_key. Returns True if removed, False if absent."""


def _is_boto3_installed() -> bool:
    try:
        return (
            importlib.util.find_spec("boto3") is not None
            and importlib.util.find_spec("botocore") is not None
        )
    except Exception:
        return False


def _sanitize_r2_endpoint(raw_endpoint: str, raw_account_id: str) -> str:
    endpoint = (raw_endpoint or "").strip()
    if endpoint:
        return endpoint
    account_id = (raw_account_id or "").strip()
    if account_id and _R2_ACCOUNT_ID_RE.fullmatch(account_id):
        return f"https://{account_id}.r2.cloudflarestorage.com"
    return ""


def _is_s3_not_found_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    err = response.get("Error") or {}
    code = str(err.get("Code", "")).strip()
    http_status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return code in ("NoSuchKey", "404", "NotFound") or http_status == 404


class R2ProctoringStorage(ProctoringStorageBackend):
    """Cloudflare R2 private S3-compatible storage backend (lazy boto3, no init I/O)."""

    def __init__(self, verified_live: bool = False):
        self._bucket_name = (getattr(settings, "R2_BUCKET_NAME", "") or "").strip()
        self._access_key_id = (getattr(settings, "R2_ACCESS_KEY_ID", "") or "").strip()
        self._secret_access_key = (getattr(settings, "R2_SECRET_ACCESS_KEY", "") or "").strip()
        self._raw_endpoint_url = (getattr(settings, "R2_ENDPOINT_URL", "") or "").strip()
        self._account_id = (getattr(settings, "R2_ACCOUNT_ID", "") or "").strip()
        self._endpoint_url = _sanitize_r2_endpoint(self._raw_endpoint_url, self._account_id)
        self._region = (getattr(settings, "R2_REGION", "auto") or "auto").strip()
        self._boto3_installed = _is_boto3_installed()
        self._verified_live = bool(verified_live)
        self._client = None

    @property
    def backend_name(self) -> str:
        return "r2"

    def _missing_env_vars(self) -> List[str]:
        missing: List[str] = []
        if not self._bucket_name:
            missing.append("R2_BUCKET_NAME")
        if not self._access_key_id:
            missing.append("R2_ACCESS_KEY_ID")
        if not self._secret_access_key:
            missing.append("R2_SECRET_ACCESS_KEY")
        if not self._endpoint_url:
            missing.append("R2_ENDPOINT_URL (or R2_ACCOUNT_ID)")
        return missing

    def is_configured(self) -> bool:
        return len(self._missing_env_vars()) == 0 and self._boto3_installed

    def status_dict(self) -> Dict[str, object]:
        missing = self._missing_env_vars()
        configured = len(missing) == 0 and self._boto3_installed
        if configured:
            status = "configured"
            message = "Cloudflare R2 private storage credentials are configured (live connectivity not verified)."
        elif missing:
            status = "not_configured"
            message = (
                "Cloudflare R2 is not configured yet. Missing environment variables: "
                + ", ".join(missing)
                + "."
            )
        else:
            status = "missing_dependency"
            message = "R2 environment variables are set, but boto3/botocore is not installed."
        return {
            "backend": self.backend_name,
            "configured": configured,
            "boto3_installed": self._boto3_installed,
            "bucket_name": self._bucket_name,
            "missing_env_vars": missing,
            "verified_live": self._verified_live,
            "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
            "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
            "status": status,
            "message": message,
        }

    def _get_client(self):
        if not self.is_configured():
            missing = self._missing_env_vars()
            if missing:
                raise StorageNotConfiguredError(
                    "Cloudflare R2 storage is not configured (missing: " + ", ".join(missing) + ")."
                )
            raise StorageNotConfiguredError(
                "Cloudflare R2 storage dependency 'boto3' is not installed."
            )
        if self._client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                self._boto3_installed = False
                raise StorageNotConfiguredError(
                    "Cloudflare R2 storage dependency 'boto3' is not installed."
                ) from exc
            self._client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url,
                aws_access_key_id=self._access_key_id,
                aws_secret_access_key=self._secret_access_key,
                region_name=self._region,
                config=Config(signature_version="s3v4"),
            )
        return self._client

    @staticmethod
    def _build_put_object_kwargs(
        bucket_name: str,
        key: str,
        payload: bytes,
        content_type: str,
    ) -> Dict[str, object]:
        kwargs: Dict[str, object] = {
            "Bucket": bucket_name,
            "Key": key,
            "Body": payload,
            "ContentType": (content_type or "application/octet-stream").strip(),
        }
        if payload:
            checksum_b64 = base64.b64encode(hashlib.sha256(payload).digest()).decode("ascii")
            kwargs["ChecksumSHA256"] = checksum_b64
        return kwargs

    def put_chunk(self, object_key: str, raw_bytes: bytes, content_type: str) -> Dict[str, object]:
        key = _validate_object_key(object_key)
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            raise StorageValidationError("Media chunk payload is empty or invalid.")
        client = self._get_client()
        payload = bytes(raw_bytes)
        put_kwargs = self._build_put_object_kwargs(
            self._bucket_name,
            key,
            payload,
            content_type,
        )
        try:
            client.put_object(**put_kwargs)
        except TypeError as exc:
            if "ChecksumSHA256" in put_kwargs and "ChecksumSHA256" in str(exc):
                put_kwargs.pop("ChecksumSHA256", None)
                client.put_object(**put_kwargs)
            else:
                raise
        except Exception as exc:
            if (
                "ChecksumSHA256" in put_kwargs
                and type(exc).__name__ == "ParamValidationError"
                and "ChecksumSHA256" in str(exc)
            ):
                put_kwargs.pop("ChecksumSHA256", None)
                client.put_object(**put_kwargs)
            else:
                raise
        return {
            "object_key": key,
            "size_bytes": len(payload),
            "sha256": compute_sha256(payload),
            "backend": self.backend_name,
        }

    def open_chunk(self, object_key: str) -> Tuple[BinaryIO, int]:
        key = _validate_object_key(object_key)
        client = self._get_client()
        try:
            response = client.get_object(Bucket=self._bucket_name, Key=key)
        except Exception as exc:
            if _is_s3_not_found_error(exc):
                raise FileNotFoundError("Proctoring evidence object not found.") from exc
            raise
        body = response["Body"]
        size_bytes = int(response.get("ContentLength", 0))
        return body, size_bytes

    def delete_object(self, object_key: str) -> bool:
        key = _validate_object_key(object_key)
        client = self._get_client()
        try:
            client.delete_object(Bucket=self._bucket_name, Key=key)
        except Exception as exc:
            if _is_s3_not_found_error(exc):
                return False
            raise
        return True

    def create_presigned_get_url(
        self,
        object_key: str,
        ttl_seconds: Optional[int] = None,
        response_content_type: Optional[str] = None,
    ) -> str:
        """Generate a short-lived private presigned GET URL for R2 playback."""
        key = _validate_object_key(object_key)
        client = self._get_client()
        ttl = _clamp_ttl(ttl_seconds)
        params: Dict[str, str] = {
            "Bucket": self._bucket_name,
            "Key": key,
        }
        if response_content_type and isinstance(response_content_type, str):
            clean_ct = response_content_type.split(";", 1)[0].strip().lower()
            if clean_ct:
                params["ResponseContentType"] = clean_ct
        return str(client.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl))


def _resolve_setting_dir(raw_dir: object) -> Optional[str]:
    if not raw_dir:
        return None
    raw_str = str(raw_dir).strip()
    if not raw_str:
        return None
    if os.path.isabs(raw_str):
        return os.path.realpath(os.path.abspath(raw_str))
    base_dir = str(getattr(settings, "BASE_DIR", os.getcwd()))
    return os.path.realpath(os.path.abspath(os.path.join(base_dir, raw_str)))


class LocalPrivateProctoringStorage(ProctoringStorageBackend):
    """Private local-disk dev storage strictly isolated outside UPLOAD_DIR/PHOTO_DIR."""

    def __init__(self, root_dir: Optional[str] = None):
        configured_root = (
            root_dir
            if root_dir is not None
            else getattr(settings, "PROCTORING_LOCAL_ROOT", "")
        )
        if not configured_root:
            base_dir = str(getattr(settings, "BASE_DIR", os.getcwd()))
            configured_root = os.path.join(base_dir, "private_proctoring")
        self._root_dir = str(configured_root).strip()

    @property
    def backend_name(self) -> str:
        return "local_dev"

    def _validate_root_isolation(self) -> Tuple[str, str]:
        if not self._root_dir or _has_control_chars(self._root_dir):
            raise StorageNotConfiguredError("Local proctoring storage root is not configured.")

        base_abs = os.path.abspath(self._root_dir)
        if os.path.islink(base_abs):
            raise StorageValidationError("Local proctoring storage root must not be a symlink.")
        base_real = os.path.realpath(base_abs)
        if os.path.normcase(base_real) != os.path.normcase(base_abs):
            raise StorageValidationError("Local proctoring storage root failed canonical path check.")

        forbidden_dirs = (
            _resolve_setting_dir(getattr(settings, "UPLOAD_DIR", "")),
            _resolve_setting_dir(getattr(settings, "PHOTO_DIR", "")),
        )
        norm_root = os.path.normcase(base_real)
        for pub_real in forbidden_dirs:
            if not pub_real:
                continue
            norm_pub = os.path.normcase(pub_real)
            try:
                common = os.path.normcase(os.path.commonpath([base_real, pub_real]))
            except ValueError:
                # Different drives/mounts cannot overlap.
                continue
            if common == norm_pub or common == norm_root:
                raise StorageNotConfiguredError(
                    "Local proctoring storage root must be isolated from UPLOAD_DIR and PHOTO_DIR."
                )

        return base_abs, base_real

    def is_configured(self) -> bool:
        try:
            self._validate_root_isolation()
            return True
        except (StorageNotConfiguredError, StorageValidationError, OSError):
            return False

    def status_dict(self) -> Dict[str, object]:
        try:
            self._validate_root_isolation()
            configured = True
            status = "local_dev_ready"
            message = "Local private development storage is configured (not for production)."
            missing: List[str] = []
        except (StorageNotConfiguredError, StorageValidationError, OSError) as exc:
            configured = False
            status = "misconfigured"
            message = str(exc)
            missing = ["PROCTORING_LOCAL_ROOT (must be isolated from UPLOAD_DIR/PHOTO_DIR)"]
        return {
            "backend": self.backend_name,
            "configured": configured,
            "boto3_installed": _is_boto3_installed(),
            "bucket_name": "",
            "missing_env_vars": missing,
            "verified_live": False,
            "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
            "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
            "status": status,
            "message": message,
        }

    def _assert_no_symlink_components(self, base_abs: str, parts: List[str]) -> str:
        current = base_abs
        if os.path.islink(current):
            raise StorageValidationError("Symlink detected in proctoring storage root.")
        for part in parts:
            current = os.path.join(current, part)
            if os.path.islink(current):
                raise StorageValidationError("Symlink detected in proctoring storage path.")
        return current

    def _resolve_safe_path(self, object_key: str, create_parents: bool = False) -> str:
        key = _validate_object_key(object_key)
        base_abs, base_real = self._validate_root_isolation()
        parts = key.split("/")

        candidate = self._assert_no_symlink_components(base_abs, parts)
        if create_parents:
            parent_dir = os.path.dirname(candidate)
            os.makedirs(parent_dir, exist_ok=True)
            # Re-check every component after directory creation.
            candidate = self._assert_no_symlink_components(base_abs, parts)

        candidate_abs = os.path.abspath(candidate)
        candidate_real = os.path.realpath(candidate_abs)
        if os.path.normcase(candidate_real) != os.path.normcase(candidate_abs):
            raise StorageValidationError("Proctoring storage path failed canonical verification.")

        try:
            common = os.path.normcase(os.path.commonpath([base_real, candidate_real]))
        except ValueError as exc:
            raise StorageValidationError("Proctoring storage path escaped root.") from exc

        norm_root = os.path.normcase(base_real)
        if common != norm_root or os.path.normcase(candidate_real) == norm_root:
            raise StorageValidationError("Proctoring storage path escaped root.")
        return candidate_real

    def put_chunk(self, object_key: str, raw_bytes: bytes, content_type: str) -> Dict[str, object]:
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            raise StorageValidationError("Media chunk payload is empty or invalid.")
        key = _validate_object_key(object_key)
        target = self._resolve_safe_path(key, create_parents=True)
        parent = os.path.dirname(target)
        payload = bytes(raw_bytes)

        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
        try:
            with os.fdopen(fd, "wb") as tmp_fh:
                tmp_fh.write(payload)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())
            # Reject if target became a symlink while writing temp file.
            if os.path.islink(target):
                raise StorageValidationError("Target proctoring path is a symlink.")
            os.replace(tmp_path, target)
        except Exception:
            try:
                if os.path.lexists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise

        return {
            "object_key": key,
            "size_bytes": len(payload),
            "sha256": compute_sha256(payload),
            "backend": self.backend_name,
        }

    def open_chunk(self, object_key: str) -> Tuple[BinaryIO, int]:
        target = self._resolve_safe_path(object_key, create_parents=False)
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            fd = os.open(target, flags)
        except FileNotFoundError:
            raise
        except OSError as exc:
            eloop = getattr(os, "ELOOP", None) or getattr(__import__("errno"), "ELOOP", None)
            if eloop is not None and exc.errno == eloop:
                raise StorageValidationError("Refusing to open symlinked proctoring evidence file.") from exc
            raise

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise StorageValidationError("Proctoring evidence object is not a regular file.")
            fh = os.fdopen(fd, "rb")
        except Exception:
            os.close(fd)
            raise
        return fh, int(st.st_size)

    def delete_object(self, object_key: str) -> bool:
        target = self._resolve_safe_path(object_key, create_parents=False)
        if not os.path.lexists(target):
            return False
        if os.path.islink(target):
            raise StorageValidationError("Refusing to delete symlinked proctoring evidence path.")
        try:
            os.unlink(target)
        except FileNotFoundError:
            return False
        return True


class InMemoryProctoringStorage(ProctoringStorageBackend):
    """Thread-safe in-memory storage adapter for automated unit/integration tests."""

    def __init__(self):
        self._lock = threading.Lock()
        self._objects: Dict[str, Tuple[bytes, str]] = {}

    @property
    def backend_name(self) -> str:
        return "memory"

    def is_configured(self) -> bool:
        return True

    def status_dict(self) -> Dict[str, object]:
        with self._lock:
            count = len(self._objects)
        return {
            "backend": self.backend_name,
            "configured": True,
            "boto3_installed": _is_boto3_installed(),
            "bucket_name": "",
            "missing_env_vars": [],
            "verified_live": False,
            "object_count": count,
            "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
            "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
            "status": "memory_test_ready",
            "message": "In-memory proctoring storage adapter active (for tests only).",
        }

    def put_chunk(self, object_key: str, raw_bytes: bytes, content_type: str) -> Dict[str, object]:
        key = _validate_object_key(object_key)
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            raise StorageValidationError("Media chunk payload is empty or invalid.")
        payload = bytes(raw_bytes)
        ct = (content_type or "application/octet-stream").strip()
        with self._lock:
            self._objects[key] = (payload, ct)
        return {
            "object_key": key,
            "size_bytes": len(payload),
            "sha256": compute_sha256(payload),
            "backend": self.backend_name,
        }

    def open_chunk(self, object_key: str) -> Tuple[BinaryIO, int]:
        key = _validate_object_key(object_key)
        with self._lock:
            entry = self._objects.get(key)
        if entry is None:
            raise FileNotFoundError("Proctoring evidence object not found.")
        payload, _ct = entry
        return io.BytesIO(payload), len(payload)

    def delete_object(self, object_key: str) -> bool:
        key = _validate_object_key(object_key)
        with self._lock:
            removed = self._objects.pop(key, None)
        return removed is not None


class UnconfiguredProctoringStorage(ProctoringStorageBackend):
    """Safe fail-closed fallback when no valid storage backend is available."""

    def __init__(self, reason: str = "Proctoring evidence storage is not configured."):
        self._reason = str(reason or "Proctoring evidence storage is not configured.")

    @property
    def backend_name(self) -> str:
        return "none"

    def is_configured(self) -> bool:
        return False

    def status_dict(self) -> Dict[str, object]:
        return {
            "backend": self.backend_name,
            "configured": False,
            "boto3_installed": _is_boto3_installed(),
            "bucket_name": "",
            "missing_env_vars": [],
            "verified_live": False,
            "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
            "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
            "status": "not_configured",
            "message": self._reason,
        }

    def put_chunk(self, object_key: str, raw_bytes: bytes, content_type: str) -> Dict[str, object]:
        raise StorageNotConfiguredError(self._reason)

    def open_chunk(self, object_key: str) -> Tuple[BinaryIO, int]:
        raise StorageNotConfiguredError(self._reason)

    def delete_object(self, object_key: str) -> bool:
        raise StorageNotConfiguredError(self._reason)


def get_proctoring_storage(backend_override: Optional[str] = None) -> ProctoringStorageBackend:
    """
    Resolve the configured proctoring storage backend without live network calls.
    - 'r2': returns R2ProctoringStorage (honestly reports unconfigured if env/boto3 missing).
    - 'local_dev': enabled only when PROCTORING_ALLOW_LOCAL_DEV_STORAGE or DEBUG is True.
    - 'memory': returns InMemoryProctoringStorage (for tests/explicit override).
    - 'none': returns UnconfiguredProctoringStorage.
    """
    raw = (
        backend_override
        if backend_override is not None
        else getattr(settings, "PROCTORING_STORAGE_BACKEND", "r2")
    )
    backend = (str(raw or "r2")).strip().lower()

    if backend == "r2":
        return R2ProctoringStorage()
    if backend == "local_dev":
        allow_local = bool(getattr(settings, "PROCTORING_ALLOW_LOCAL_DEV_STORAGE", False))
        is_debug = bool(getattr(settings, "DEBUG", False))
        if allow_local or is_debug:
            return LocalPrivateProctoringStorage()
        return UnconfiguredProctoringStorage(
            "local_dev storage backend is disabled unless PROCTORING_ALLOW_LOCAL_DEV_STORAGE=True or DEBUG=True."
        )
    if backend == "memory":
        if bool(getattr(settings, "DEBUG", False)) or backend_override == "memory":
            return InMemoryProctoringStorage()
        return UnconfiguredProctoringStorage(
            "memory storage backend is disabled outside DEBUG/explicit test override."
        )
    if backend == "none":
        return UnconfiguredProctoringStorage("Proctoring evidence storage is disabled ('none').")
    return UnconfiguredProctoringStorage(
        f"Unsupported PROCTORING_STORAGE_BACKEND '{backend}'."
    )


def _get_signing_key() -> bytes:
    """Derive domain-separated HMAC signing key (never uses a hardcoded fallback)."""
    raw = (getattr(settings, "PROCTORING_SIGNING_SECRET", "") or "").strip()
    if not raw:
        try:
            raw = (getattr(settings, "SECRET_KEY", "") or "").strip()
        except Exception:
            raw = ""
    if not raw:
        raise StorageNotConfiguredError("Proctoring signing secret is not configured.")
    return hashlib.sha256(b"between:proctoring_evidence:v1:" + raw.encode("utf-8")).digest()


def _sign_evidence_message(chunk_uuid: str, recording_uuid: str, kind: str, exp_int: int) -> str:
    msg = f"proctoring_evidence:v1:{chunk_uuid}:{recording_uuid}:{kind}:{exp_int}".encode("utf-8")
    return hmac.new(_get_signing_key(), msg, hashlib.sha256).hexdigest()


def create_signed_playback_url(
    chunk_id,
    recording_id,
    media_kind: str,
    ttl_seconds: Optional[int] = None,
) -> str:
    """
    Create a short-lived relative HMAC-SHA256 signed playback URL bound to
    (chunk_id, recording_id, media_kind, exp). Never exposes storage creds or keys.
    """
    chunk_uuid = _normalize_uuid(chunk_id, "chunk_id")
    recording_uuid = _normalize_uuid(recording_id, "recording_id")
    kind = _normalize_media_kind(media_kind)
    ttl = _clamp_ttl(ttl_seconds)
    exp_int = int(time.time()) + ttl
    sig = _sign_evidence_message(chunk_uuid, recording_uuid, kind, exp_int)
    return f"/api/v1/admin/recruitment/proctoring/evidence/{chunk_uuid}?exp={exp_int}&sig={sig}"


def verify_signed_evidence_token(
    chunk_id,
    recording_id,
    media_kind: str,
    exp_raw,
    sig_raw,
) -> Tuple[bool, str]:
    """
    Verify an HMAC-SHA256 signed playback token in constant time.
    Returns (is_valid, reason_code).
    """
    try:
        chunk_uuid = _normalize_uuid(chunk_id, "chunk_id")
        recording_uuid = _normalize_uuid(recording_id, "recording_id")
    except StorageValidationError:
        return False, "invalid_id"

    try:
        kind = _normalize_media_kind(media_kind)
    except StorageValidationError:
        return False, "invalid_media_kind"

    if not sig_raw or not isinstance(sig_raw, str):
        return False, "missing_signature"
    if exp_raw is None or isinstance(exp_raw, bool):
        return False, "missing_expiry"
    if isinstance(exp_raw, str):
        exp_str = exp_raw.strip()
        if not exp_str:
            return False, "missing_expiry"
        try:
            exp_int = int(exp_str)
        except ValueError:
            return False, "invalid_expiry"
    elif isinstance(exp_raw, int):
        exp_int = exp_raw
    else:
        return False, "invalid_expiry"

    now = int(time.time())
    if exp_int < now:
        return False, "expired"
    if exp_int > now + HARD_MAX_SIGNED_URL_TTL_SECONDS + _EXPIRY_CLOCK_SKEW_SECONDS:
        return False, "invalid_expiry"

    try:
        expected = _sign_evidence_message(chunk_uuid, recording_uuid, kind, exp_int)
    except StorageNotConfiguredError:
        return False, "signing_not_configured"

    sig_clean = sig_raw.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sig_clean):
        return False, "invalid_signature"
    if not hmac.compare_digest(expected, sig_clean):
        return False, "invalid_signature"
    return True, "ok"
