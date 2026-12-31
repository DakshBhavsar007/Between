"""
Admin Continuous Proctoring Evidence Review APIs (Phase 3K)
───────────────────────────────────────────────────────────
Provides read-only evidence inspection, short-lived signed streaming with
single byte-range HTTP 206 support, event acknowledgment, and append-only
human review decisions for authorized recruitment staff.

RBAC:
- super_admin / admin / hiring_manager / reviewer : allowed
- support_admin                                   : denied (403)
- unauthenticated / public_key / candidate        : denied (401 / 403)

Privacy & Security Invariants:
- Never trusts client-supplied actor identity, role, or review timestamps.
- Never exposes raw object keys, storage credentials, HMAC signatures, or
  permanent public media URLs.
- Never exposes raw GPS coordinates outside GET .../location (and never in
  AdminAuditLog details).
- Strips base64 image/screenshot blobs from legacy attempt.proctoring_flags.
- Never mutates Candidate.pipeline_stage, Candidate.status, or attempt scores.
- Never provides bulk/zip evidence downloads; streams one chunk per request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, F, Q
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from jose import JWTError, jwt

from api import decorators as _decorators
from api.decorators import require_admin_role
from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    ProctoringConsent,
    ProctoringEvent,
    ProctoringLocationSample,
    ProctoringRecording,
    ProctoringRecordingChunk,
    ProctoringReview,
)
from api.services.assessment_invitation_service import get_invitation_status
from api.services.assessment_result_release_service import (
    _is_coding_verified,
    compute_release_state,
    is_attempt_released_to_candidate,
)
from api.services.proctoring_session_service import (
    compute_location_gaps,
    compute_track_gaps,
)
from api.services.proctoring_storage import (
    StorageNotConfiguredError,
    StorageValidationError,
    create_signed_playback_url,
    get_proctoring_storage,
    verify_chunk_sha256,
    verify_signed_evidence_token,
)
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)

ALLOWED_PROCTORING_ROLES = ("super_admin", "hiring_manager", "reviewer")
_EXPANDED_ALLOWED_ROLES = frozenset({"super_admin", "admin", "hiring_manager", "reviewer"})

VALID_REVIEW_STATUSES = frozenset(choice[0] for choice in ProctoringRecording.REVIEW_STATUS_CHOICES)
VALID_RECORDING_STATUSES = frozenset(choice[0] for choice in ProctoringRecording.RECORDING_STATUS_CHOICES)
VALID_SESSION_STATES = frozenset(choice[0] for choice in ProctoringRecording.SESSION_STATE_CHOICES)

EVIDENCE_CHECKED_KEYS = ("video", "audio", "location", "timeline")
MAX_REVIEW_NOTES_CHARS = 4000
MAX_EVENT_NOTE_CHARS = 1000
COORDINATE_ROUNDING_DECIMALS = 3
STREAM_CHUNK_BYTES = 65536
MAX_INTEGRITY_VERIFY_BYTES = 25 * 1024 * 1024

SHORTLISTED_STAGES = (
    "aptitude",
    "coding",
    "ai_interview",
    "human_interview",
    "final_selection",
    "offer",
)
COMPLETED_ATTEMPT_STATUSES = ("submitted", "completed", "evaluated")
STARTED_OR_COMPLETED_STATUSES = ("in_progress", "submitted", "completed", "evaluated")
FAILED_RECORDING_STATUSES = ("failed", "incomplete", "corrupted")
AWAITING_REVIEW_STATUSES = ("pending_review", "in_review")

GPS_DISCLAIMER = (
    "Browser GPS availability and accuracy are not guaranteed and are not "
    "proof of identity or cheating."
)

_SAFE_MEDIA_MIME_TYPES = frozenset({
    "video/webm",
    "video/mp4",
    "audio/webm",
    "audio/ogg",
    "audio/mp4",
    "audio/mpeg",
    "audio/wav",
})

_FORBIDDEN_AUDIT_KEYS = frozenset({
    "object_key",
    "manifest_key",
    "assembled_object_key",
    "object_prefix",
    "snapshot_object_key",
    "latitude",
    "longitude",
    "lat",
    "lng",
    "initial_lat",
    "initial_lng",
    "latest_lat",
    "latest_lng",
    "location_history",
    "sig",
    "signature",
    "token",
    "secret",
    "password",
    "bytes",
    "raw_bytes",
    "playback_url",
    "access_token",
    "screenshot",
    "image",
    "data_url",
})

_BLOB_KEYS = frozenset({
    "screenshot",
    "screenshot_url",
    "screenshot_base64",
    "image",
    "image_base64",
    "snapshot",
    "snapshot_base64",
    "snapshot_object_key",
    "frame",
    "frame_base64",
    "data_url",
    "base64",
    "raw_bytes",
    "object_key",
    "manifest_key",
    "assembled_object_key",
    "object_prefix",
})

_COORD_KEYS = frozenset({
    "latitude",
    "longitude",
    "lat",
    "lng",
    "initial_lat",
    "initial_lng",
    "latest_lat",
    "latest_lng",
    "coords",
    "coordinates",
    "location_history",
})

_BYTE_RANGE_RE = re.compile(r"^bytes=(\d{0,18})-(\d{0,18})$")


def _client_ip(request) -> str:
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()[:45]
    return (request.META.get("REMOTE_ADDR") or "")[:45]


def _normalized_admin_role(request) -> str:
    raw = str(getattr(request, "admin_role", "") or "").strip().lower()
    if raw == "admin":
        return "super_admin"
    return raw or "unknown"


def _sanitize_audit_details(details: Optional[dict]) -> dict:
    if not isinstance(details, dict):
        return {}
    cleaned: Dict[str, Any] = {}
    for key, val in details.items():
        k_str = str(key)
        if k_str.lower() in _FORBIDDEN_AUDIT_KEYS:
            continue
        if isinstance(val, dict):
            cleaned[k_str] = _sanitize_audit_details(val)
        elif isinstance(val, (str, int, float, bool)) or val is None:
            if isinstance(val, str) and (
                val.startswith("data:image/") or val.startswith("data:video/") or val.startswith("data:audio/")
            ):
                continue
            cleaned[k_str] = val[:255] if isinstance(val, str) else val
        elif isinstance(val, list):
            cleaned[k_str] = [
                v[:100] if isinstance(v, str) else v
                for v in val[:25]
                if isinstance(v, (str, int, float, bool)) or v is None
            ]
    return cleaned


def _audit(
    request,
    action: str,
    target_type: str,
    target_id: Any,
    details: Optional[dict] = None,
    *,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
) -> None:
    """Write a sanitized AdminAuditLog entry (never logs media bytes, coords, keys, or tokens)."""
    try:
        AdminAuditLog.objects.create(
            admin_email=(actor_email or getattr(request, "admin_email", None) or "unknown")[:255],
            admin_role=(actor_role or _normalized_admin_role(request))[:50],
            action=str(action)[:100],
            target_type=str(target_type)[:50],
            target_id=str(target_id)[:255],
            details=_sanitize_audit_details(details),
            ip_address=_client_ip(request),
        )
    except Exception as exc:
        logger.warning("Failed to record proctoring audit log (%s)", type(exc).__name__)


def _validate_uuid(raw: Any, label: str) -> str:
    if raw is None or not str(raw).strip():
        raise ValueError(f"Invalid {label} format.")
    try:
        return str(uuid.UUID(str(raw).strip()))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid {label} format.") from exc


def _parse_json_object(request) -> Tuple[Optional[dict], Optional[JsonResponse]]:
    raw_body = request.body
    if not raw_body:
        return {}, None
    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body."), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Request body must be a JSON object."), status=400)
    return data, None


def _safe_storage_status() -> dict:
    try:
        storage = get_proctoring_storage()
        status = storage.status_dict()
        if isinstance(status, dict):
            # Never leak credential fields even if a backend accidentally included one.
            blocked_keys = ("access_key", "secret_key", "secret", "password", "token")
            return {
                k: v
                for k, v in status.items()
                if not any(b in str(k).lower() for b in blocked_keys)
            }
    except StorageNotConfiguredError:
        return {
            "configured": False,
            "status": "not_configured",
            "message": "Proctoring media storage is not configured.",
        }
    except Exception as exc:
        logger.warning("Failed to fetch proctoring storage status (%s)", type(exc).__name__)
    return {
        "configured": False,
        "status": "unavailable",
        "message": "Proctoring storage status is currently unavailable.",
    }


def _round_coord(val: Optional[float]) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, COORDINATE_ROUNDING_DECIMALS)


def _is_recording_deleted_or_expired(recording: Optional[ProctoringRecording], now=None) -> Tuple[bool, bool]:
    """Return (is_deleted, is_retention_expired)."""
    if recording is None:
        return False, False
    ref_now = now or timezone.now()
    is_deleted = bool(recording.deleted_at is not None or recording.recording_status == "deleted")
    is_expired = bool(
        recording.retention_expires_at is not None and recording.retention_expires_at <= ref_now
    )
    return is_deleted, is_expired


def _sanitize_nested_metadata(value: Any, *, strip_coords: bool = True, depth: int = 0) -> Any:
    """Strip base64 blobs, object keys, and optionally GPS coordinates from JSON payloads."""
    if depth > 4:
        return None
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _BLOB_KEYS:
                continue
            if strip_coords and kl in _COORD_KEYS:
                continue
            sanitized = _sanitize_nested_metadata(v, strip_coords=strip_coords, depth=depth + 1)
            if sanitized is not None or v is None:
                out[str(k)] = sanitized
        return out
    if isinstance(value, list):
        return [
            _sanitize_nested_metadata(item, strip_coords=strip_coords, depth=depth + 1)
            for item in value[:100]
        ]
    if isinstance(value, str):
        if (
            value.startswith("data:image/")
            or value.startswith("data:video/")
            or value.startswith("data:audio/")
            or (len(value) > 500 and ";base64," in value[:100])
        ):
            return "[redacted_media_blob]"
        return value[:1000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


def _serialize_review(review: Optional[ProctoringReview]) -> Optional[dict]:
    if review is None:
        return None
    return {
        "id": str(review.id),
        "attempt_id": str(review.attempt_id),
        "recording_id": str(review.recording_id) if review.recording_id else None,
        "reviewer_email": review.reviewer_email,
        "reviewer_role": review.reviewer_role,
        "previous_status": review.previous_status,
        "review_status": review.review_status,
        "internal_notes": review.internal_notes,
        "evidence_checked": review.evidence_checked if isinstance(review.evidence_checked, dict) else {},
        "created_at": review.created_at.isoformat() if review.created_at else None,
    }


def _serialize_event(event: ProctoringEvent, *, strip_coords: bool = True) -> dict:
    return {
        "id": str(event.id),
        "attempt_id": str(event.attempt_id),
        "recording_id": str(event.recording_id) if event.recording_id else None,
        "event_type": event.event_type,
        "severity": event.severity,
        "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        "duration_ms": event.duration_ms,
        "details": _sanitize_nested_metadata(event.details, strip_coords=strip_coords)
        if isinstance(event.details, dict)
        else {},
        "has_snapshot": bool(event.snapshot_object_key),
        "acknowledged_by": event.acknowledged_by,
        "acknowledged_at": event.acknowledged_at.isoformat() if event.acknowledged_at else None,
        "review_note": event.review_note,
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


def _serialize_consent(consent: ProctoringConsent) -> dict:
    return {
        "id": str(consent.id),
        "policy_version": consent.policy_version,
        "location_mode": consent.location_mode,
        "location_purpose": consent.location_purpose,
        "consent_camera": bool(consent.consent_camera),
        "consent_microphone": bool(consent.consent_microphone),
        "consent_location": bool(consent.consent_location),
        "consent_recording": bool(consent.consent_recording),
        "alternative_requested": bool(consent.alternative_requested),
        "accommodation_note": consent.accommodation_note,
        "has_ip_recorded": bool(consent.ip_address),
        "accepted_at": consent.accepted_at.isoformat() if consent.accepted_at else None,
        "withdrawn_at": consent.withdrawn_at.isoformat() if consent.withdrawn_at else None,
    }


def _load_attempt_or_error(attempt_id: str) -> Tuple[Optional[ApplicantRoundAttempt], Optional[str], Optional[JsonResponse]]:
    try:
        aid = _validate_uuid(attempt_id, "attempt_id")
    except ValueError as exc:
        return None, None, JsonResponse(error_response(str(exc)), status=400)

    attempt = (
        ApplicantRoundAttempt.objects.select_related(
            "candidate", "round", "round__session"
        )
        .filter(id=aid, candidate__deleted_at__isnull=True)
        .first()
    )
    if attempt is None:
        return None, aid, JsonResponse(error_response("Proctoring session attempt not found."), status=404)
    if str(attempt.candidate.session_id) != str(attempt.round.session_id):
        return None, aid, JsonResponse(error_response("Session mismatch."), status=403)
    return attempt, aid, None


def _empty_track_gap() -> dict:
    return {
        "verified_count": 0,
        "failed_count": 0,
        "max_chunk_index": None,
        "missing_indices": [],
        "gap_count": 0,
    }


def _safe_compute_gaps(recording: Optional[ProctoringRecording]) -> dict:
    if recording is None:
        return {"video": _empty_track_gap(), "audio": _empty_track_gap()}
    try:
        raw = compute_track_gaps(recording)
        if isinstance(raw, dict):
            return raw
    except Exception as exc:
        logger.warning("compute_track_gaps failed (%s)", type(exc).__name__)
    return {"video": _empty_track_gap(), "audio": _empty_track_gap()}


def _safe_compute_location_gaps(samples: List[dict], interval_seconds: int) -> List[dict]:
    try:
        raw = compute_location_gaps(samples, interval_seconds=interval_seconds)
        if isinstance(raw, list):
            return raw
    except Exception as exc:
        logger.warning("compute_location_gaps failed (%s)", type(exc).__name__)
    return []


def _parse_bool_flag(raw_value: Optional[str]) -> bool:
    return str(raw_value or "").strip().lower() in ("true", "1", "yes")


def _build_assessment_summary(attempt: ApplicantRoundAttempt) -> dict:
    """Section 10F read-only assessment summary strictly separate from proctoring review."""
    rnd = attempt.round
    rt = rnd.round_type if rnd else ""
    coding_verified = bool(_is_coding_verified(attempt)) if rt == "coding" else None
    score = None
    if rt == "mcq":
        score = attempt.mcq_score
    elif rt == "coding":
        score = attempt.coding_score if coding_verified else None
    elif rt == "interview":
        score = attempt.interview_score
    elif rt == "human_interview":
        score = attempt.human_interview_score
    return {
        "round_type": rt,
        "completion_state": attempt.status,
        "release_state": compute_release_state(attempt),
        "result_released": bool(is_attempt_released_to_candidate(attempt)),
        "score": score,
        "coding_verified": coding_verified,
        "passing_score": rnd.passing_score if rnd else None,
        "separate_from_proctoring": True,
    }


def _extract_track_gap_summary(gaps_result: dict, media_kind: str) -> dict:
    if isinstance(gaps_result, dict) and media_kind in gaps_result:
        val = gaps_result[media_kind]
        if isinstance(val, dict):
            return val
        if isinstance(val, list):
            return {**_empty_track_gap(), "missing_indices": val, "gap_count": len(val)}
    key = f"{media_kind}_gaps"
    if isinstance(gaps_result, dict) and isinstance(gaps_result.get(key), list):
        vals = gaps_result[key]
        return {**_empty_track_gap(), "missing_indices": vals, "gap_count": len(vals)}
    return _empty_track_gap()


def _safe_media_mime(raw_mime: Optional[str], media_kind: str) -> str:
    base = str(raw_mime or "").split(";", 1)[0].strip().lower()
    if base == "audio/x-wav":
        base = "audio/wav"
    if base in _SAFE_MEDIA_MIME_TYPES:
        return base
    return "audio/webm" if media_kind == "audio" else "video/webm"


def _build_track_counts(recording: Optional[ProctoringRecording], media_kind: str) -> dict:
    counts = {
        "total": 0,
        "presigned": 0,
        "uploaded": 0,
        "verified": 0,
        "failed": 0,
        "missing": 0,
        "total_size_bytes": 0,
        "total_duration_ms": 0,
    }
    if recording is None:
        return counts
    qs = ProctoringRecordingChunk.objects.filter(recording=recording, media_kind=media_kind)
    for row in qs.values("upload_status", "size_bytes", "duration_ms"):
        counts["total"] += 1
        st = row["upload_status"]
        if st in counts:
            counts[st] += 1
        counts["total_size_bytes"] += int(row["size_bytes"] or 0)
        counts["total_duration_ms"] += int(row["duration_ms"] or 0)
    return counts


def _serialize_chunk_evidence(
    chunk: ProctoringRecordingChunk,
    recording: ProctoringRecording,
    *,
    allow_playback: bool,
) -> Tuple[dict, Optional[str]]:
    playback_url: Optional[str] = None
    storage_error: Optional[str] = None
    if allow_playback and chunk.upload_status in ("uploaded", "verified") and chunk.object_key:
        try:
            playback_url = create_signed_playback_url(
                str(chunk.id),
                str(recording.id),
                chunk.media_kind,
            )
        except StorageNotConfiguredError:
            storage_error = "storage_not_configured"
        except StorageValidationError:
            storage_error = "storage_validation_error"
        except Exception as exc:
            logger.warning("create_signed_playback_url failed (%s)", type(exc).__name__)
            storage_error = "playback_url_unavailable"

    item = {
        "id": str(chunk.id),
        "media_kind": chunk.media_kind,
        "chunk_index": chunk.chunk_index,
        "mime_type": _safe_media_mime(chunk.mime_type, chunk.media_kind),
        "size_bytes": int(chunk.size_bytes or 0),
        "duration_ms": int(chunk.duration_ms or 0),
        "started_at": chunk.started_at.isoformat() if chunk.started_at else None,
        "ended_at": chunk.ended_at.isoformat() if chunk.ended_at else None,
        "upload_status": chunk.upload_status,
        "retry_count": int(chunk.retry_count or 0),
        "error_message": chunk.error_message,
        "sha256_checksum": chunk.sha256_checksum,
        "verified_at": chunk.verified_at.isoformat() if chunk.verified_at else None,
        "created_at": chunk.created_at.isoformat() if chunk.created_at else None,
        "playback_url": playback_url,
    }
    if storage_error:
        item["playback_error"] = storage_error
    return item, storage_error


def _parse_single_byte_range(range_header: str, total_size: int) -> Tuple[str, int, int]:
    """
    Parse a single HTTP byte Range header against total_size.
    Returns (status, start, end) where status is 'none', 'ok', or 'invalid'.
    """
    if not range_header or not range_header.strip():
        return "none", 0, max(0, total_size - 1)
    if total_size <= 0:
        return "invalid", 0, 0

    header = range_header.strip()
    if "," in header:
        return "invalid", 0, 0

    match = _BYTE_RANGE_RE.fullmatch(header)
    if not match:
        return "invalid", 0, 0

    start_raw, end_raw = match.groups()
    if not start_raw and not end_raw:
        return "invalid", 0, 0

    if not start_raw:
        try:
            suffix = int(end_raw)
        except ValueError:
            return "invalid", 0, 0
        if suffix <= 0:
            return "invalid", 0, 0
        start = max(0, total_size - suffix)
        return "ok", start, total_size - 1

    try:
        start = int(start_raw)
    except ValueError:
        return "invalid", 0, 0
    if start >= total_size:
        return "invalid", 0, 0

    if not end_raw:
        return "ok", start, total_size - 1

    try:
        end = int(end_raw)
    except ValueError:
        return "invalid", 0, 0
    if end < start:
        return "invalid", 0, 0
    return "ok", start, min(end, total_size - 1)


def _iter_stream_range(fh, start: int, length: int):
    """Stream bounded bytes and always close the underlying file handle/stream."""
    try:
        if start > 0:
            is_seekable = False
            seekable_fn = getattr(fh, "seekable", None)
            if callable(seekable_fn):
                try:
                    is_seekable = bool(seekable_fn())
                except Exception:
                    is_seekable = False
            if is_seekable and hasattr(fh, "seek"):
                fh.seek(start)
            else:
                skip_remaining = start
                while skip_remaining > 0:
                    discarded = fh.read(min(STREAM_CHUNK_BYTES, skip_remaining))
                    if not discarded:
                        return
                    skip_remaining -= len(discarded)

        remaining = length
        while remaining > 0:
            chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            if len(chunk) > remaining:
                chunk = chunk[:remaining]
            remaining -= len(chunk)
            yield chunk
    finally:
        closer = getattr(fh, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass


def _iter_stream_full(fh):
    try:
        while True:
            chunk = fh.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        closer = getattr(fh, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass


def _close_quietly(fh) -> None:
    closer = getattr(fh, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def _is_seekable_handle(fh) -> bool:
    seekable_fn = getattr(fh, "seekable", None)
    if not callable(seekable_fn) or not hasattr(fh, "seek"):
        return False
    try:
        return bool(seekable_fn())
    except Exception:
        return False


def _stream_hash_sha256(fh) -> Tuple[str, int]:
    """Compute SHA-256 over a file-like stream in constant O(1) memory."""
    hasher = hashlib.sha256()
    bytes_read = 0
    while True:
        piece = fh.read(STREAM_CHUNK_BYTES)
        if not piece:
            break
        hasher.update(piece)
        bytes_read += len(piece)
    return hasher.hexdigest(), bytes_read


def _verify_and_prepare_stream(storage, object_key: str, fh, expected_sha256: str):
    """
    Stream-verify a stored chunk's SHA-256 in constant O(1) memory BEFORE
    returning any byte (applies to 200 full, 206 partial Range, and >25 MB).

    Returns (verified: bool, stream_handle_or_None).
    On failure, closes the handle and returns (False, None).
    """
    expected_norm = (expected_sha256 or "").strip().lower()
    if not expected_norm or len(expected_norm) != 64:
        _close_quietly(fh)
        return False, None
    try:
        int(expected_norm, 16)
    except ValueError:
        _close_quietly(fh)
        return False, None

    is_seekable = _is_seekable_handle(fh)
    try:
        if is_seekable:
            fh.seek(0)
        actual_hex, _ = _stream_hash_sha256(fh)
    except Exception:
        _close_quietly(fh)
        raise

    if not hmac.compare_digest(actual_hex, expected_norm):
        _close_quietly(fh)
        return False, None

    if is_seekable:
        try:
            fh.seek(0)
            return True, fh
        except Exception:
            _close_quietly(fh)
            is_seekable = False

    _close_quietly(fh)
    fh2, _ = storage.open_chunk(object_key)
    return True, fh2


def _open_storage_object(
    storage,
    object_key: str,
    range_header: str,
    known_size: int,
    expected_sha256: str = "",
):
    """
    Open an evidence object via ProctoringStorageBackend.open_chunk(object_key),
    verify SHA-256 via constant-memory streaming BEFORE serving any byte (200,
    partial 206 Range, or large payloads), and always close handles.

    Returns (status_code, total_size, start, end, iterator_or_bytes).
    status_code == 422 indicates integrity verification failure (fail closed).
    Raises StorageNotConfiguredError, StorageValidationError, or FileNotFoundError.
    """
    fh, reported_size = storage.open_chunk(object_key)
    total_size = int(reported_size) if isinstance(reported_size, int) and reported_size >= 0 else max(0, int(known_size or 0))
    range_status, start, end = _parse_single_byte_range(range_header, total_size)
    if range_status == "invalid":
        _close_quietly(fh)
        return 416, total_size, 0, 0, b""

    ok, verified_fh = _verify_and_prepare_stream(storage, object_key, fh, expected_sha256)
    if not ok or verified_fh is None:
        return 422, total_size, 0, 0, b""
    fh = verified_fh

    if range_status == "ok":
        return 206, total_size, start, end, _iter_stream_range(fh, start, end - start + 1)

    return 200, total_size, 0, max(0, total_size - 1), _iter_stream_full(fh)


def _authenticate_evidence_bearer(request) -> Tuple[Optional[dict], Optional[JsonResponse]]:
    """Authenticate stream requests strictly via Authorization: Bearer admin/reviewer JWT."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None, JsonResponse(error_response("Authentication required."), status=401)
    token = auth_header.split(" ", 1)[1].strip()
    if not token or token in ("undefined", "null"):
        return None, JsonResponse(error_response("Authentication required."), status=401)

    blocked, bl_resp = _decorators.check_token_blacklist(token)
    if blocked:
        return None, bl_resp

    try:
        payload = jwt.decode(
            token,
            _decorators.JWT_SECRET,
            algorithms=[_decorators.JWT_ALGORITHM],
        )
    except JWTError:
        return None, JsonResponse(error_response("Invalid or expired token."), status=401)

    if (
        payload.get("scope") == "embed_widget"
        or payload.get("purpose")
        or payload.get("token_type") == "portal_assessment_launch"
    ):
        return None, JsonResponse(error_response("Token cannot access proctoring evidence."), status=403)

    if not payload.get("is_admin"):
        if (
            payload.get("seeker_id")
            or payload.get("company_id")
            or payload.get("candidate_id")
            or payload.get("attempt_id")
        ):
            return None, JsonResponse(error_response("Admin or reviewer access required."), status=403)
        return None, JsonResponse(error_response("Admin or reviewer access required."), status=401)

    raw_role = str(payload.get("role") or "").strip().lower()
    if raw_role not in _EXPANDED_ALLOWED_ROLES:
        return None, JsonResponse(
            error_response("Insufficient admin privileges to access proctoring evidence."),
            status=403,
        )

    norm_role = "super_admin" if raw_role == "admin" else raw_role
    return {
        "email": str(payload.get("email") or "unknown")[:255],
        "role": norm_role,
    }, None


def _extract_safe_legacy_flags(attempt: ApplicantRoundAttempt) -> List[dict]:
    """Convert legacy attempt.proctoring_flags into timeline entries without base64 blobs."""
    flags = attempt.proctoring_flags if isinstance(attempt.proctoring_flags, list) else []
    entries: List[dict] = []
    for idx, flag in enumerate(flags[:200]):
        if isinstance(flag, dict):
            ts = (
                flag.get("timestamp")
                or flag.get("occurred_at")
                or flag.get("created_at")
                or flag.get("time")
            )
            if isinstance(ts, str):
                ts = ts.strip() or None
            else:
                ts = None
            event_type = str(flag.get("type") or flag.get("event_type") or flag.get("flag") or "legacy_flag")[:64]
            severity = str(flag.get("severity") or "info").lower()
            if severity not in ("info", "low", "medium", "high"):
                severity = "info"
            details = _sanitize_nested_metadata(flag, strip_coords=True)
            entries.append({
                "source": "legacy_proctoring_flag",
                "id": f"legacy-{idx}",
                "timestamp": ts,
                "event_type": event_type,
                "severity": severity,
                "summary": str(flag.get("message") or flag.get("description") or event_type)[:255],
                "details": details if isinstance(details, dict) else {},
            })
        elif isinstance(flag, str):
            entries.append({
                "source": "legacy_proctoring_flag",
                "id": f"legacy-{idx}",
                "timestamp": None,
                "event_type": "legacy_flag",
                "severity": "info",
                "summary": flag[:255] if not flag.startswith("data:") else "[redacted_media_blob]",
                "details": {},
            })
    return entries


# ─── Admin Endpoints ──────────────────────────────────────────────────────────


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_recruitment_overview(request):
    """GET /api/v1/admin/recruitment/proctoring/overview"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    now = timezone.now()
    shortlisted_candidates = Candidate.objects.filter(
        deleted_at__isnull=True,
        pipeline_stage__in=SHORTLISTED_STAGES,
    ).count()

    active_attempts = ApplicantRoundAttempt.objects.filter(
        candidate__deleted_at__isnull=True,
        candidate__session_id=F("round__session_id"),
    )
    pending_invitations = active_attempts.filter(
        status="pending",
        token_revoked_at__isnull=True,
        token_expires_at__gt=now,
        locked_at__isnull=True,
        started_at__isnull=True,
    ).count()
    started_assessments = active_attempts.filter(status="in_progress").count()
    completed_assessments = active_attempts.filter(
        status__in=COMPLETED_ATTEMPT_STATUSES
    ).count()
    missing_recordings = (
        active_attempts.filter(
            status__in=STARTED_OR_COMPLETED_STATUSES,
            recording__isnull=True,
        )
        .exclude(round__round_type="human_interview")
        .count()
    )

    active_recordings = ProctoringRecording.objects.filter(
        attempt__candidate__deleted_at__isnull=True,
        attempt__candidate__session_id=F("attempt__round__session_id"),
    )
    failed_recordings = (
        active_recordings.filter(
            Q(recording_status__in=FAILED_RECORDING_STATUSES)
            | Q(failed_chunks_count__gt=0)
            | Q(chunks__upload_status="failed")
        )
        .distinct()
        .count()
    )
    awaiting_review = active_recordings.filter(
        review_status__in=AWAITING_REVIEW_STATUSES
    ).count()

    counts = {
        "shortlisted_candidates": shortlisted_candidates,
        "pending_invitations": pending_invitations,
        "started_assessments": started_assessments,
        "completed_assessments": completed_assessments,
        "missing_recordings": missing_recordings,
        "failed_recordings": failed_recordings,
        "awaiting_review": awaiting_review,
    }
    _audit(
        request,
        action="view_recruitment_overview",
        target_type="proctoring_overview",
        target_id="",
        details=counts,
    )
    return JsonResponse(
        success_response({
            **counts,
            "storage_status": _safe_storage_status(),
            "admin_role": _normalized_admin_role(request),
        })
    )


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def list_proctoring_sessions(request):
    """GET /api/v1/admin/recruitment/proctoring/sessions"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    session_id = (request.GET.get("session_id") or "").strip()
    if session_id:
        try:
            session_id = _validate_uuid(session_id, "session_id")
        except ValueError as exc:
            return JsonResponse(error_response(str(exc)), status=400)

    candidate_id = (request.GET.get("candidate_id") or "").strip()
    if candidate_id:
        try:
            candidate_id = _validate_uuid(candidate_id, "candidate_id")
        except ValueError as exc:
            return JsonResponse(error_response(str(exc)), status=400)

    query = (request.GET.get("q") or "").strip()
    missing_only = _parse_bool_flag(request.GET.get("missing_only"))

    missing_qs = (
        ApplicantRoundAttempt.objects.select_related("candidate", "round", "round__session")
        .filter(
            candidate__deleted_at__isnull=True,
            candidate__session_id=F("round__session_id"),
            status__in=STARTED_OR_COMPLETED_STATUSES,
            recording__isnull=True,
        )
        .exclude(round__round_type="human_interview")
        .annotate(
            event_count=Count("proctoring_events", distinct=True),
            live_location_samples_count=Count("proctoring_location_samples", distinct=True),
        )
        .order_by("-started_at", "-id")
    )
    if session_id:
        missing_qs = missing_qs.filter(round__session_id=session_id)
    if candidate_id:
        missing_qs = missing_qs.filter(candidate_id=candidate_id)
    missing_recordings_count = missing_qs.count()

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("page_size", 25))))
    except ValueError:
        page, page_size = 1, 25

    items: List[dict] = []
    if missing_only:
        if query:
            missing_qs = missing_qs.filter(
                Q(candidate__name__icontains=query)
                | Q(candidate__email__icontains=query)
                | Q(round__name__icontains=query)
                | Q(round__session__job_title__icontains=query)
            )
        total = missing_qs.count()
        offset = (page - 1) * page_size
        attempts = list(missing_qs[offset : offset + page_size])
        for att in attempts:
            cand = att.candidate
            rnd = att.round
            sess = rnd.session
            items.append({
                "attempt_id": str(att.id),
                "recording_id": None,
                "is_missing_recording": True,
                "candidate": {
                    "id": str(cand.id),
                    "name": cand.name or "",
                    "email": cand.email or "",
                },
                "session": {
                    "id": str(sess.id),
                    "name": sess.name,
                    "job_title": sess.job_title,
                },
                "round": {
                    "id": str(rnd.id),
                    "name": rnd.name,
                    "round_type": rnd.round_type,
                    "round_number": rnd.round_number,
                },
                "attempt_status": att.status,
                "invitation_status": get_invitation_status(att),
                "recording_status": "missing",
                "session_state": "not_started",
                "review_status": "pending_review",
                "video_chunks_uploaded": 0,
                "audio_chunks_uploaded": 0,
                "uploaded_chunks": 0,
                "expected_chunks": 0,
                "failed_chunks_count": 0,
                "gap_count": 0,
                "total_size_bytes": 0,
                "duration_seconds": int(att.total_time_seconds or 0),
                "location_mode": "",
                "location_samples_count": int(getattr(att, "live_location_samples_count", 0) or 0),
                "location_verified": False,
                "location_drift_m": None,
                "event_count": int(getattr(att, "event_count", 0) or 0),
                "latest_review": None,
                "recording_started_at": None,
                "recording_ended_at": None,
                "last_heartbeat_at": None,
                "finalized_at": None,
                "retention_expires_at": None,
                "is_deleted": False,
                "retention_expired": False,
                "created_at": att.started_at.isoformat() if att.started_at else None,
            })
    else:
        qs = (
            ProctoringRecording.objects.select_related(
                "attempt",
                "attempt__candidate",
                "attempt__round",
                "attempt__round__session",
            )
            .filter(
                attempt__candidate__deleted_at__isnull=True,
                attempt__candidate__session_id=F("attempt__round__session_id"),
            )
            .annotate(
                event_count=Count("attempt__proctoring_events", distinct=True),
                live_location_samples_count=Count("attempt__proctoring_location_samples", distinct=True),
            )
            .order_by("-created_at", "-id")
        )

        if session_id:
            qs = qs.filter(attempt__round__session_id=session_id)
        if candidate_id:
            qs = qs.filter(attempt__candidate_id=candidate_id)

        review_status = (request.GET.get("review_status") or "").strip().lower()
        if review_status:
            if review_status not in VALID_REVIEW_STATUSES:
                return JsonResponse(error_response("Invalid review_status filter."), status=400)
            qs = qs.filter(review_status=review_status)

        recording_status = (request.GET.get("recording_status") or "").strip().lower()
        if recording_status:
            if recording_status not in VALID_RECORDING_STATUSES:
                return JsonResponse(error_response("Invalid recording_status filter."), status=400)
            qs = qs.filter(recording_status=recording_status)

        session_state = (request.GET.get("session_state") or "").strip().lower()
        if session_state:
            if session_state not in VALID_SESSION_STATES:
                return JsonResponse(error_response("Invalid session_state filter."), status=400)
            qs = qs.filter(session_state=session_state)

        if query:
            qs = qs.filter(
                Q(attempt__candidate__name__icontains=query)
                | Q(attempt__candidate__email__icontains=query)
                | Q(attempt__round__name__icontains=query)
                | Q(attempt__round__session__job_title__icontains=query)
            )

        total = qs.count()
        offset = (page - 1) * page_size
        recordings = list(qs[offset : offset + page_size])

        attempt_ids = [rec.attempt_id for rec in recordings]
        latest_reviews: Dict[Any, ProctoringReview] = {}
        if attempt_ids:
            for rev in (
                ProctoringReview.objects.filter(attempt_id__in=attempt_ids)
                .order_by("attempt_id", "-created_at")
            ):
                if rev.attempt_id not in latest_reviews:
                    latest_reviews[rev.attempt_id] = rev

        for rec in recordings:
            att = rec.attempt
            cand = att.candidate
            rnd = att.round
            sess = rnd.session
            is_deleted, is_expired = _is_recording_deleted_or_expired(rec)
            live_samples = int(getattr(rec, "live_location_samples_count", rec.location_samples_count) or 0)
            items.append({
                "attempt_id": str(att.id),
                "recording_id": str(rec.id),
                "is_missing_recording": False,
                "candidate": {
                    "id": str(cand.id),
                    "name": cand.name or "",
                    "email": cand.email or "",
                },
                "session": {
                    "id": str(sess.id),
                    "name": sess.name,
                    "job_title": sess.job_title,
                },
                "round": {
                    "id": str(rnd.id),
                    "name": rnd.name,
                    "round_type": rnd.round_type,
                    "round_number": rnd.round_number,
                },
                "attempt_status": att.status,
                "invitation_status": get_invitation_status(att),
                "recording_status": rec.recording_status,
                "session_state": rec.session_state,
                "review_status": rec.review_status,
                "video_chunks_uploaded": int(rec.video_chunks_uploaded or 0),
                "audio_chunks_uploaded": int(rec.audio_chunks_uploaded or 0),
                "uploaded_chunks": int(rec.uploaded_chunks or 0),
                "expected_chunks": int(rec.expected_chunks or 0),
                "failed_chunks_count": int(rec.failed_chunks_count or 0),
                "gap_count": int(rec.gap_count or 0),
                "total_size_bytes": int(rec.total_size_bytes or 0),
                "duration_seconds": int(rec.duration_seconds or 0),
                "location_mode": rec.location_mode,
                "location_samples_count": 0 if (is_deleted or is_expired) else live_samples,
                "location_verified": bool(rec.initial_lat is not None and rec.initial_lng is not None and not is_deleted and not is_expired),
                "location_drift_m": None if (is_deleted or is_expired) else rec.location_drift_m,
                "event_count": int(getattr(rec, "event_count", 0) or 0),
                "latest_review": _serialize_review(latest_reviews.get(rec.attempt_id)),
                "recording_started_at": rec.recording_started_at.isoformat() if rec.recording_started_at else None,
                "recording_ended_at": rec.recording_ended_at.isoformat() if rec.recording_ended_at else None,
                "last_heartbeat_at": rec.last_heartbeat_at.isoformat() if rec.last_heartbeat_at else None,
                "finalized_at": rec.finalized_at.isoformat() if rec.finalized_at else None,
                "retention_expires_at": rec.retention_expires_at.isoformat() if rec.retention_expires_at else None,
                "is_deleted": is_deleted,
                "retention_expired": is_expired,
                "created_at": rec.created_at.isoformat() if rec.created_at else None,
            })

    role = _normalized_admin_role(request)
    _audit(
        request,
        action="list_proctoring_sessions",
        target_type="proctoring_session",
        target_id="",
        details={
            "result_count": len(items),
            "total": total,
            "page": page,
            "has_search": bool(query),
            "missing_only": missing_only,
        },
    )
    return JsonResponse(
        success_response({
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "missing_recordings_count": missing_recordings_count,
            "storage_status": _safe_storage_status(),
            "admin_role": role,
            "permissions": {
                "can_view": True,
                "can_review": True,
                "can_acknowledge_events": True,
                "can_export_bulk": False,
                "can_modify_pipeline": False,
            },
        })
    )


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_proctoring_session_detail(request, attempt_id):
    """GET /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt, aid, err_resp = _load_attempt_or_error(attempt_id)
    if err_resp is not None or attempt is None:
        return err_resp

    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    is_deleted, is_expired = _is_recording_deleted_or_expired(recording)

    consents = list(ProctoringConsent.objects.filter(attempt=attempt).order_by("-accepted_at"))
    latest_consent = consents[0] if consents else None

    gaps_result = _safe_compute_gaps(recording)
    video_counts = _build_track_counts(recording, "video")
    audio_counts = _build_track_counts(recording, "audio")

    reviews = list(ProctoringReview.objects.filter(attempt=attempt).order_by("-created_at"))
    latest_review = reviews[0] if reviews else None

    events_qs = ProctoringEvent.objects.filter(attempt=attempt)
    event_total = events_qs.count()
    unack_events = events_qs.filter(acknowledged_at__isnull=True).count()
    location_event_count = events_qs.filter(
        Q(event_type__icontains="location")
        | Q(event_type__icontains="gps")
        | Q(event_type__icontains="geo")
    ).count()
    actual_samples_count = ProctoringLocationSample.objects.filter(attempt=attempt).count()

    cand = attempt.candidate
    rnd = attempt.round
    sess = rnd.session
    invitation_status = get_invitation_status(attempt)

    _audit(
        request,
        action="view_proctoring_session",
        target_type="proctoring_session",
        target_id=aid,
        details={
            "recording_id": str(recording.id) if recording else "",
            "recording_status": recording.recording_status if recording else "none",
            "review_status": recording.review_status if recording else "pending_review",
        },
    )

    return JsonResponse(
        success_response({
            "attempt_id": str(attempt.id),
            "recording_id": str(recording.id) if recording else None,
            "invitation_status": invitation_status,
            "candidate": {
                "id": str(cand.id),
                "name": cand.name or "",
                "email": cand.email or "",
            },
            "session": {
                "id": str(sess.id),
                "name": sess.name,
                "job_title": sess.job_title,
            },
            "round": {
                "id": str(rnd.id),
                "name": rnd.name,
                "round_type": rnd.round_type,
                "round_number": rnd.round_number,
                "time_limit_minutes": rnd.time_limit_minutes,
            },
            "attempt": {
                "status": attempt.status,
                "invitation_status": invitation_status,
                "started_at": attempt.started_at.isoformat() if attempt.started_at else None,
                "submitted_at": attempt.submitted_at.isoformat() if attempt.submitted_at else None,
                "locked_at": attempt.locked_at.isoformat() if attempt.locked_at else None,
                "total_time_seconds": attempt.total_time_seconds,
            },
            "assessment_summary": _build_assessment_summary(attempt),
            "consent_snapshot": {
                "latest": _serialize_consent(latest_consent) if latest_consent else None,
                "history": [_serialize_consent(c) for c in consents],
            },
            "recording": {
                "exists": recording is not None,
                "storage_backend": recording.storage_backend if recording else "none",
                "recording_status": recording.recording_status if recording else "pending",
                "session_state": recording.session_state if recording else "not_started",
                "review_status": recording.review_status if recording else "pending_review",
                "mime_type": recording.mime_type if recording else "",
                "video_codec": recording.video_codec if recording else "",
                "audio_codec": recording.audio_codec if recording else "",
                "sha256_manifest": recording.sha256_manifest if recording else "",
                "expected_chunks": int(recording.expected_chunks or 0) if recording else 0,
                "uploaded_chunks": int(recording.uploaded_chunks or 0) if recording else 0,
                "failed_chunks_count": int(recording.failed_chunks_count or 0) if recording else 0,
                "gap_count": int(recording.gap_count or 0) if recording else 0,
                "total_size_bytes": int(recording.total_size_bytes or 0) if recording else 0,
                "duration_seconds": int(recording.duration_seconds or 0) if recording else 0,
                "recording_started_at": recording.recording_started_at.isoformat() if recording and recording.recording_started_at else None,
                "recording_ended_at": recording.recording_ended_at.isoformat() if recording and recording.recording_ended_at else None,
                "last_heartbeat_at": recording.last_heartbeat_at.isoformat() if recording and recording.last_heartbeat_at else None,
                "finalized_at": recording.finalized_at.isoformat() if recording and recording.finalized_at else None,
                "retention_expires_at": recording.retention_expires_at.isoformat() if recording and recording.retention_expires_at else None,
                "is_deleted": is_deleted,
                "retention_expired": is_expired,
            },
            "tracks": {
                "video": {
                    **video_counts,
                    "gaps": _extract_track_gap_summary(gaps_result, "video"),
                },
                "audio": {
                    **audio_counts,
                    "gaps": _extract_track_gap_summary(gaps_result, "audio"),
                },
            },
            "location_status": {
                "location_mode": recording.location_mode if recording else (latest_consent.location_mode if latest_consent else "required_gps"),
                "consent_granted": bool(latest_consent and latest_consent.consent_location and latest_consent.withdrawn_at is None),
                "consent_withdrawn_at": latest_consent.withdrawn_at.isoformat() if latest_consent and latest_consent.withdrawn_at else None,
                "initial_verified": bool(recording and recording.initial_lat is not None and recording.initial_lng is not None and not is_deleted and not is_expired),
                "initial_accuracy_m": None if (not recording or is_deleted or is_expired) else recording.initial_accuracy_m,
                "latest_accuracy_m": None if (not recording or is_deleted or is_expired) else recording.latest_accuracy_m,
                "location_drift_m": None if (not recording or is_deleted or is_expired) else recording.location_drift_m,
                "samples_count": 0 if (is_deleted or is_expired) else actual_samples_count,
                "gps_sampling_interval_seconds": int(recording.gps_sampling_interval_seconds or 60) if recording else 60,
                "location_events_count": location_event_count,
                "coordinates_endpoint": f"/api/v1/admin/recruitment/proctoring/sessions/{aid}/location",
                "disclaimer": GPS_DISCLAIMER,
            },
            "events_summary": {
                "total": event_total,
                "unacknowledged": unack_events,
            },
            "latest_review": _serialize_review(latest_review),
            "review_history": [_serialize_review(r) for r in reviews],
            "storage_status": _safe_storage_status(),
        })
    )


def _get_track_evidence(request, attempt_id: str, media_kind: str) -> JsonResponse:
    attempt, aid, err_resp = _load_attempt_or_error(attempt_id)
    if err_resp is not None or attempt is None:
        return err_resp

    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    is_deleted, is_expired = _is_recording_deleted_or_expired(recording)
    allow_playback = bool(recording is not None and not is_deleted and not is_expired)

    chunks_data: List[dict] = []
    playback_errors: List[str] = []
    if recording is not None:
        chunks = list(
            ProctoringRecordingChunk.objects.filter(
                recording=recording,
                media_kind=media_kind,
            ).order_by("chunk_index")
        )
        for chunk in chunks:
            item, pb_err = _serialize_chunk_evidence(
                chunk,
                recording,
                allow_playback=allow_playback,
            )
            chunks_data.append(item)
            if pb_err and pb_err not in playback_errors:
                playback_errors.append(pb_err)

    gaps_result = _safe_compute_gaps(recording)
    gap_summary = _extract_track_gap_summary(gaps_result, media_kind)

    payload: Dict[str, Any] = {
        "attempt_id": aid,
        "recording_id": str(recording.id) if recording else None,
        "media_kind": media_kind,
        "recording_status": recording.recording_status if recording else "pending",
        "session_state": recording.session_state if recording else "not_started",
        "is_deleted": is_deleted,
        "retention_expired": is_expired,
        "chunks": chunks_data,
        "total_chunks": len(chunks_data),
        "gap_summary": gap_summary,
        "playback_errors": playback_errors,
        "storage_status": _safe_storage_status(),
    }

    if media_kind == "audio":
        audio_events = list(
            ProctoringEvent.objects.filter(attempt=attempt)
            .filter(
                Q(event_type__icontains="audio")
                | Q(event_type__icontains="mic")
                | Q(event_type__icontains="microphone")
            )
            .order_by("occurred_at")
        )
        payload["audio_events"] = [_serialize_event(ev, strip_coords=True) for ev in audio_events]

    action_name = "view_proctoring_video_evidence" if media_kind == "video" else "view_proctoring_audio_evidence"
    _audit(
        request,
        action=action_name,
        target_type="proctoring_recording",
        target_id=str(recording.id) if recording else aid,
        details={
            "attempt_id": aid,
            "media_kind": media_kind,
            "chunk_count": len(chunks_data),
            "is_deleted": is_deleted,
            "retention_expired": is_expired,
        },
    )
    return JsonResponse(success_response(payload))


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_video_evidence(request, attempt_id):
    """GET /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>/video"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    return _get_track_evidence(request, attempt_id, "video")


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_audio_evidence(request, attempt_id):
    """GET /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>/audio"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    return _get_track_evidence(request, attempt_id, "audio")


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_location_evidence(request, attempt_id):
    """GET /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>/location"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt, aid, err_resp = _load_attempt_or_error(attempt_id)
    if err_resp is not None or attempt is None:
        return err_resp

    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    is_deleted, is_expired = _is_recording_deleted_or_expired(recording)

    latest_consent = (
        ProctoringConsent.objects.filter(attempt=attempt)
        .order_by("-accepted_at")
        .first()
    )

    samples_data: List[dict] = []
    if not is_deleted and not is_expired:
        for sample in ProctoringLocationSample.objects.filter(attempt=attempt).order_by("captured_at"):
            samples_data.append({
                "id": str(sample.id),
                "latitude": _round_coord(sample.latitude),
                "longitude": _round_coord(sample.longitude),
                "accuracy_m": sample.accuracy_m,
                "captured_at": sample.captured_at.isoformat() if sample.captured_at else None,
                "source": sample.source,
            })

    initial_summary = None
    latest_summary = None
    if not is_deleted and not is_expired:
        if recording and recording.initial_lat is not None and recording.initial_lng is not None:
            initial_summary = {
                "latitude": _round_coord(recording.initial_lat),
                "longitude": _round_coord(recording.initial_lng),
                "accuracy_m": recording.initial_accuracy_m,
            }
        elif samples_data:
            first_s = samples_data[0]
            initial_summary = {
                "latitude": first_s["latitude"],
                "longitude": first_s["longitude"],
                "accuracy_m": first_s["accuracy_m"],
                "captured_at": first_s["captured_at"],
            }

        if recording and recording.latest_lat is not None and recording.latest_lng is not None:
            latest_summary = {
                "latitude": _round_coord(recording.latest_lat),
                "longitude": _round_coord(recording.latest_lng),
                "accuracy_m": recording.latest_accuracy_m,
            }
        elif samples_data:
            last_s = samples_data[-1]
            latest_summary = {
                "latitude": last_s["latitude"],
                "longitude": last_s["longitude"],
                "accuracy_m": last_s["accuracy_m"],
                "captured_at": last_s["captured_at"],
            }

    loc_events = list(
        ProctoringEvent.objects.filter(attempt=attempt)
        .filter(
            Q(event_type__icontains="location")
            | Q(event_type__icontains="gps")
            | Q(event_type__icontains="geo")
        )
        .order_by("occurred_at")
    )

    location_mode = (
        recording.location_mode
        if recording
        else (latest_consent.location_mode if latest_consent else "required_gps")
    )

    gps_interval_seconds = int(recording.gps_sampling_interval_seconds or 60) if recording else 60
    location_gaps = [] if (is_deleted or is_expired) else _safe_compute_location_gaps(samples_data, gps_interval_seconds)

    # Audit log intentionally omits raw GPS coordinates.
    _audit(
        request,
        action="view_proctoring_location_evidence",
        target_type="proctoring_session",
        target_id=aid,
        details={
            "attempt_id": aid,
            "location_mode": location_mode,
            "sample_count": len(samples_data),
            "gap_count": len(location_gaps),
            "is_deleted": is_deleted,
            "retention_expired": is_expired,
        },
    )

    return JsonResponse(
        success_response({
            "attempt_id": aid,
            "recording_id": str(recording.id) if recording else None,
            "location_mode": location_mode,
            "consent_status": {
                "consent_recorded": latest_consent is not None,
                "consent_location": bool(latest_consent and latest_consent.consent_location and latest_consent.withdrawn_at is None),
                "policy_version": latest_consent.policy_version if latest_consent else None,
                "accepted_at": latest_consent.accepted_at.isoformat() if latest_consent and latest_consent.accepted_at else None,
                "withdrawn_at": latest_consent.withdrawn_at.isoformat() if latest_consent and latest_consent.withdrawn_at else None,
            },
            "is_deleted": is_deleted,
            "retention_expired": is_expired,
            "samples": samples_data,
            "sample_count": len(samples_data),
            "gaps": location_gaps,
            "initial_summary": initial_summary,
            "latest_summary": latest_summary,
            "location_drift_m": None if (not recording or is_deleted or is_expired) else recording.location_drift_m,
            "gps_interval_seconds": gps_interval_seconds,
            "gps_sampling_interval_seconds": gps_interval_seconds,
            "missing_or_unavailable_events": [_serialize_event(ev, strip_coords=True) for ev in loc_events],
            "disclaimer": GPS_DISCLAIMER,
        })
    )


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def get_proctoring_timeline(request, attempt_id):
    """GET /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>/timeline"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt, aid, err_resp = _load_attempt_or_error(attempt_id)
    if err_resp is not None or attempt is None:
        return err_resp

    entries: List[dict] = []

    # 1. ApplicantRoundAttempt lifecycle milestones
    for field_name, label in (
        ("started_at", "Assessment attempt started"),
        ("submitted_at", "Assessment attempt submitted"),
        ("locked_at", "Assessment attempt locked"),
    ):
        ts_val = getattr(attempt, field_name, None)
        if ts_val is not None:
            entries.append({
                "source": "attempt_lifecycle",
                "id": f"attempt-{field_name}",
                "timestamp": ts_val.isoformat(),
                "event_type": f"attempt_{field_name}",
                "severity": "info",
                "summary": label,
                "details": {"attempt_status": attempt.status},
            })

    # 2. ProctoringConsent accepted / withdrawn
    for consent in ProctoringConsent.objects.filter(attempt=attempt).order_by("accepted_at"):
        if consent.accepted_at:
            entries.append({
                "source": "consent",
                "id": f"consent-accepted-{consent.id}",
                "timestamp": consent.accepted_at.isoformat(),
                "event_type": "consent_accepted",
                "severity": "info",
                "summary": f"Proctoring consent recorded ({consent.policy_version})",
                "details": {
                    "consent_camera": bool(consent.consent_camera),
                    "consent_microphone": bool(consent.consent_microphone),
                    "consent_location": bool(consent.consent_location),
                    "consent_recording": bool(consent.consent_recording),
                    "alternative_requested": bool(consent.alternative_requested),
                    "location_mode": consent.location_mode,
                },
            })
        if consent.withdrawn_at:
            entries.append({
                "source": "consent",
                "id": f"consent-withdrawn-{consent.id}",
                "timestamp": consent.withdrawn_at.isoformat(),
                "event_type": "consent_withdrawn",
                "severity": "medium",
                "summary": "Proctoring consent withdrawn",
                "details": {"policy_version": consent.policy_version},
            })

    # 3. ProctoringRecording started / ended / finalized / deleted
    recording = ProctoringRecording.objects.filter(attempt=attempt).first()
    if recording is not None:
        for field_name, evt_type, label, sev in (
            ("recording_started_at", "recording_started", "Recording session started", "info"),
            ("recording_ended_at", "recording_ended", "Recording session ended", "info"),
            ("finalized_at", "recording_finalized", "Recording session finalized", "info"),
            ("deleted_at", "recording_deleted", "Recording data deleted", "info"),
        ):
            ts_val = getattr(recording, field_name, None)
            if ts_val is not None:
                entries.append({
                    "source": "recording",
                    "id": f"recording-{field_name}",
                    "timestamp": ts_val.isoformat(),
                    "event_type": evt_type,
                    "severity": sev,
                    "summary": label,
                    "details": {
                        "recording_status": recording.recording_status,
                        "session_state": recording.session_state,
                    },
                })

    # 4. ProctoringEvent rows
    for ev in ProctoringEvent.objects.filter(attempt=attempt).order_by("occurred_at"):
        entries.append({
            "source": "proctoring_event",
            "id": str(ev.id),
            "timestamp": ev.occurred_at.isoformat() if ev.occurred_at else None,
            "event_type": ev.event_type,
            "severity": ev.severity,
            "duration_ms": ev.duration_ms,
            "summary": ev.event_type.replace("_", " ").title(),
            "details": _sanitize_nested_metadata(ev.details, strip_coords=True)
            if isinstance(ev.details, dict)
            else {},
            "acknowledged_by": ev.acknowledged_by,
            "acknowledged_at": ev.acknowledged_at.isoformat() if ev.acknowledged_at else None,
            "review_note": ev.review_note,
        })

    # 5. Legacy attempt.proctoring_flags (scrubbed of base64 screenshot blobs)
    entries.extend(_extract_safe_legacy_flags(attempt))

    # Deterministic chronological sort (entries without timestamps placed at end).
    entries.sort(key=lambda item: (item["timestamp"] is None, item["timestamp"] or "", item["id"]))

    _audit(
        request,
        action="view_proctoring_timeline",
        target_type="proctoring_session",
        target_id=aid,
        details={"attempt_id": aid, "entry_count": len(entries)},
    )

    return JsonResponse(
        success_response({
            "attempt_id": aid,
            "recording_id": str(recording.id) if recording else None,
            "entries": entries,
            "total": len(entries),
        })
    )


@csrf_exempt
def stream_proctoring_evidence(request, chunk_id):
    """GET /api/v1/admin/recruitment/proctoring/evidence/<chunk_id>[?exp=...&sig=...]"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    exp_raw = request.GET.get("exp")
    sig_raw = request.GET.get("sig")
    using_signed_url = exp_raw is not None or sig_raw is not None

    actor: Optional[dict] = None
    if not using_signed_url:
        actor, auth_err = _authenticate_evidence_bearer(request)
        if auth_err is not None:
            return auth_err

    try:
        norm_chunk_id = _validate_uuid(chunk_id, "chunk_id")
    except ValueError as exc:
        return JsonResponse(error_response(str(exc)), status=400)

    chunk = (
        ProctoringRecordingChunk.objects.select_related(
            "recording", "recording__attempt", "recording__attempt__candidate", "recording__attempt__round"
        )
        .filter(id=norm_chunk_id)
        .first()
    )

    if chunk is not None:
        cand_obj = getattr(getattr(chunk.recording, "attempt", None), "candidate", None)
        rnd_obj = getattr(getattr(chunk.recording, "attempt", None), "round", None)
        if (
            cand_obj is None
            or cand_obj.deleted_at is not None
            or rnd_obj is None
            or str(cand_obj.session_id) != str(rnd_obj.session_id)
        ):
            if using_signed_url:
                return JsonResponse(error_response("Invalid evidence link."), status=403)
            return JsonResponse(error_response("Evidence chunk not found."), status=404)

    if using_signed_url:
        if chunk is None:
            # Return 403 rather than 404 to prevent chunk UUID enumeration via signed endpoint.
            return JsonResponse(error_response("Invalid evidence link."), status=403)
        verify_res = verify_signed_evidence_token(
            norm_chunk_id,
            str(chunk.recording_id),
            chunk.media_kind,
            exp_raw,
            sig_raw,
        )
        if isinstance(verify_res, tuple):
            is_valid, reason = bool(verify_res[0]), str(verify_res[1])
        else:
            is_valid, reason = bool(verify_res), "invalid"
        if not is_valid:
            if reason == "signing_not_configured":
                return JsonResponse(error_response("Proctoring evidence signing is not configured."), status=503)
            msg = "Evidence link has expired." if reason == "expired" else "Invalid evidence link."
            return JsonResponse(error_response(msg), status=403)
        audit_email = "signed_playback_url"
        audit_role = "signed_url"
    else:
        if chunk is None:
            return JsonResponse(error_response("Evidence chunk not found."), status=404)
        audit_email = actor["email"] if actor else "unknown"
        audit_role = actor["role"] if actor else "unknown"

    recording = chunk.recording
    is_deleted, is_expired = _is_recording_deleted_or_expired(recording)
    if is_deleted:
        return JsonResponse(error_response("Evidence has been deleted."), status=410)
    if is_expired:
        return JsonResponse(error_response("Evidence retention period has expired."), status=410)
    if chunk.upload_status not in ("uploaded", "verified") or not chunk.object_key:
        return JsonResponse(error_response("Evidence chunk is not available."), status=404)

    range_header = request.META.get("HTTP_RANGE", "")
    expected_sha256 = (chunk.sha256_checksum or "").strip()
    try:
        storage = get_proctoring_storage()
        status_code, total_size, start, end, body = _open_storage_object(
            storage,
            chunk.object_key,
            range_header,
            int(chunk.size_bytes or 0),
            expected_sha256=expected_sha256,
        )
    except StorageNotConfiguredError:
        return JsonResponse(error_response("Proctoring media storage is not configured."), status=503)
    except FileNotFoundError:
        return JsonResponse(error_response("Evidence media object was not found."), status=404)
    except StorageValidationError:
        return JsonResponse(error_response("Evidence access rejected by storage validation."), status=403)
    except Exception as exc:
        logger.error("stream_proctoring_evidence failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("Unable to stream evidence chunk."), status=500)

    if status_code == 416:
        resp = HttpResponse(status=416)
        resp["Content-Range"] = f"bytes */{total_size}"
        resp["Accept-Ranges"] = "bytes"
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "private, no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp

    if status_code == 422:
        logger.warning("Proctoring chunk failed SHA-256 verification (chunk_id=%s)", norm_chunk_id)
        _audit(
            request,
            action="stream_proctoring_evidence_corrupted",
            target_type="proctoring_chunk",
            target_id=norm_chunk_id,
            details={
                "attempt_id": str(recording.attempt_id),
                "recording_id": str(recording.id),
                "media_kind": chunk.media_kind,
                "chunk_index": chunk.chunk_index,
                "status_code": 422,
                "auth_mode": "signed_url" if using_signed_url else "bearer_jwt",
            },
            actor_email=audit_email,
            actor_role=audit_role,
        )
        err_resp = JsonResponse(
            {
                "success": False,
                "data": {"code": "chunk_corrupted"},
                "error": "Evidence chunk failed integrity verification.",
            },
            status=422,
        )
        err_resp["X-Content-Type-Options"] = "nosniff"
        err_resp["Cache-Control"] = "private, no-store"
        err_resp["Referrer-Policy"] = "no-referrer"
        return err_resp

    content_type = _safe_media_mime(chunk.mime_type, chunk.media_kind)
    ext_map = {
        "video/mp4": "mp4",
        "audio/mp4": "m4a",
        "audio/ogg": "ogg",
        "audio/wav": "wav",
        "audio/mpeg": "mp3",
    }
    ext = ext_map.get(content_type, "webm")
    safe_filename = f"{chunk.media_kind}_{chunk.chunk_index}.{ext}"

    if isinstance(body, (bytes, bytearray)):
        resp = HttpResponse(bytes(body), status=status_code, content_type=content_type)
        content_length = len(body)
    else:
        resp = StreamingHttpResponse(body, status=status_code, content_type=content_type)
        content_length = (end - start + 1) if status_code == 206 else total_size

    resp["Accept-Ranges"] = "bytes"
    if content_length and content_length > 0:
        resp["Content-Length"] = str(content_length)
    elif status_code == 206:
        resp["Content-Length"] = str(end - start + 1)
    if status_code == 206:
        resp["Content-Range"] = f"bytes {start}-{end}/{total_size}"

    resp["Content-Disposition"] = f'inline; filename="{safe_filename}"'
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    resp["Referrer-Policy"] = "no-referrer"

    _audit(
        request,
        action="stream_proctoring_evidence",
        target_type="proctoring_chunk",
        target_id=norm_chunk_id,
        details={
            "attempt_id": str(recording.attempt_id),
            "recording_id": str(recording.id),
            "media_kind": chunk.media_kind,
            "chunk_index": chunk.chunk_index,
            "status_code": status_code,
            "auth_mode": "signed_url" if using_signed_url else "bearer_jwt",
        },
        actor_email=audit_email,
        actor_role=audit_role,
    )
    return resp


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def submit_proctoring_review(request, attempt_id):
    """POST /api/v1/admin/recruitment/proctoring/sessions/<attempt_id>/review"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        aid = _validate_uuid(attempt_id, "attempt_id")
    except ValueError as exc:
        return JsonResponse(error_response(str(exc)), status=400)

    data, parse_err = _parse_json_object(request)
    if parse_err is not None or data is None:
        return parse_err

    raw_status = data.get("review_status")
    if not isinstance(raw_status, str):
        return JsonResponse(error_response("review_status is required."), status=400)
    review_status = raw_status.strip().lower()
    if review_status not in VALID_REVIEW_STATUSES:
        return JsonResponse(
            error_response(
                f"Invalid review_status. Must be one of: {', '.join(sorted(VALID_REVIEW_STATUSES))}."
            ),
            status=400,
        )

    raw_checked = data.get("evidence_checked", {})
    if not isinstance(raw_checked, dict):
        return JsonResponse(error_response("evidence_checked must be a JSON object."), status=400)
    evidence_checked: Dict[str, bool] = {}
    for key in EVIDENCE_CHECKED_KEYS:
        if key in raw_checked:
            if not isinstance(raw_checked[key], bool):
                return JsonResponse(
                    error_response(f"evidence_checked.{key} must be a boolean."),
                    status=400,
                )
            evidence_checked[key] = raw_checked[key]
        else:
            evidence_checked[key] = False

    raw_notes = data.get("internal_notes", "")
    if raw_notes is None:
        raw_notes = ""
    if not isinstance(raw_notes, str):
        return JsonResponse(error_response("internal_notes must be a string."), status=400)
    internal_notes = raw_notes.strip()
    if len(internal_notes) > MAX_REVIEW_NOTES_CHARS:
        return JsonResponse(
            error_response(f"internal_notes cannot exceed {MAX_REVIEW_NOTES_CHARS} characters."),
            status=400,
        )

    # Actor identity and role come exclusively from verified JWT claims.
    actor_email = str(getattr(request, "admin_email", None) or "unknown")[:255]
    actor_role = _normalized_admin_role(request)[:50]

    with transaction.atomic():
        attempt = (
            ApplicantRoundAttempt.objects.select_for_update()
            .select_related("candidate", "round")
            .filter(id=aid, candidate__deleted_at__isnull=True)
            .first()
        )
        if attempt is None:
            return JsonResponse(error_response("Proctoring session attempt not found."), status=404)
        if str(attempt.candidate.session_id) != str(attempt.round.session_id):
            return JsonResponse(error_response("Session mismatch."), status=403)

        recording = ProctoringRecording.objects.select_for_update().filter(attempt=attempt).first()
        if recording is not None:
            previous_status = recording.review_status
        else:
            prev_rev = ProctoringReview.objects.filter(attempt=attempt).order_by("-created_at").first()
            previous_status = prev_rev.review_status if prev_rev else ""

        review = ProctoringReview.objects.create(
            candidate=attempt.candidate,
            attempt=attempt,
            recording=recording,
            reviewer_email=actor_email,
            reviewer_role=actor_role,
            previous_status=previous_status,
            review_status=review_status,
            internal_notes=internal_notes,
            evidence_checked=evidence_checked,
        )

        # Intentionally never mutates Candidate.pipeline_stage, Candidate.status, or attempt scores.
        if recording is not None:
            recording.review_status = review_status
            recording.save(update_fields=["review_status", "updated_at"])

    _audit(
        request,
        action="proctoring_review_updated",
        target_type="proctoring_review",
        target_id=str(review.id),
        details={
            "attempt_id": aid,
            "recording_id": str(recording.id) if recording else "",
            "previous_status": previous_status,
            "review_status": review_status,
            "evidence_checked": evidence_checked,
        },
        actor_email=actor_email,
        actor_role=actor_role,
    )

    return JsonResponse(
        success_response({
            "review": _serialize_review(review),
            "review_status": review_status,
        }),
        status=201,
    )


@csrf_exempt
@require_admin_role(*ALLOWED_PROCTORING_ROLES)
def acknowledge_proctoring_event(request, event_id):
    """POST /api/v1/admin/recruitment/proctoring/events/<event_id>/acknowledge"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        eid = _validate_uuid(event_id, "event_id")
    except ValueError as exc:
        return JsonResponse(error_response(str(exc)), status=400)

    data, parse_err = _parse_json_object(request)
    if parse_err is not None or data is None:
        return parse_err

    has_note_field = "review_note" in data
    review_note = ""
    if has_note_field:
        raw_note = data.get("review_note")
        if raw_note is None:
            raw_note = ""
        if not isinstance(raw_note, str):
            return JsonResponse(error_response("review_note must be a string."), status=400)
        review_note = raw_note.strip()
        if len(review_note) > MAX_EVENT_NOTE_CHARS:
            return JsonResponse(
                error_response(f"review_note cannot exceed {MAX_EVENT_NOTE_CHARS} characters."),
                status=400,
            )

    actor_email = str(getattr(request, "admin_email", None) or "unknown")[:255]
    actor_role = _normalized_admin_role(request)[:50]

    with transaction.atomic():
        event = (
            ProctoringEvent.objects.select_for_update()
            .select_related("attempt", "attempt__candidate", "attempt__round")
            .filter(id=eid, attempt__candidate__deleted_at__isnull=True)
            .first()
        )
        if event is None:
            return JsonResponse(error_response("Proctoring event not found."), status=404)
        if str(event.attempt.candidate.session_id) != str(event.attempt.round.session_id):
            return JsonResponse(error_response("Session mismatch."), status=403)

        event.acknowledged_by = actor_email
        event.acknowledged_at = timezone.now()
        if has_note_field:
            event.review_note = review_note
        event.save(update_fields=["acknowledged_by", "acknowledged_at", "review_note"])

    _audit(
        request,
        action="proctoring_event_acknowledged",
        target_type="proctoring_event",
        target_id=eid,
        details={
            "attempt_id": str(event.attempt_id),
            "event_type": event.event_type,
            "has_note": bool(event.review_note),
        },
        actor_email=actor_email,
        actor_role=actor_role,
    )

    return JsonResponse(success_response({"event": _serialize_event(event, strip_coords=True)}))
