"""
Phase 3A — Assessment Invitation Token Security & Submission Helpers
─────────────────────────────────────────────────────────────────────
Provides:
- CSPRNG token generation (`secrets.token_urlsafe(32)`) stored strictly as
  SHA-256 `token_hash` + short `token_prefix`.
- Opaque, unique, non-authenticating `access_token` sentinel so the existing
  NOT NULL UNIQUE column on ApplicantRoundAttempt stays compatible without
  ever persisting raw invitation tokens or altering migrations.
- Token resolution checking `token_hash` first, with an explicitly gated,
  default-OFF compatibility fallback (`ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS`)
  ONLY for legacy rows where `token_hash IS NULL`. When disabled (default),
  pre-Phase-3A unexpired links with `token_hash IS NULL` stop authenticating
  until re-issued via `generate_test_links(round_id=...)`.
- Strict revocation, expiration, cross-session, and attempt-lock checks.
- Single-round, concurrency-safe invitation creation (`select_for_update`).
- Canonical submission digest helper for idempotency-key verification.
- Advisory-only score evaluation helper (never auto-hires/rejects).
"""

from datetime import timedelta
import hashlib
import hmac
import json
import os
import secrets
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from api.models import (
    ApplicantRoundAttempt,
    Candidate,
    ProctoringConsent,
    ProctoringRecording,
    RoundType,
    Session,
    SessionRound,
)

HASHED_SENTINEL_PREFIX = "hashed:"
DEFAULT_INVITATION_EXPIRY_DAYS = 7
MAX_INVITATION_EXPIRY_DAYS = 30
DEFAULT_FRONTEND_URL = "https://between.indevs.in"
LEGACY_PLAINTEXT_TOKENS_SETTING = "ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS"
_TRUTHY_FLAG_VALUES = frozenset({"1", "true", "yes", "on"})
SUBMITTED_STATUSES = frozenset({"submitted", "completed", "evaluated"})


class InvitationServiceError(Exception):
    """Structured domain error for assessment invitation lifecycle operations."""

    def __init__(self, message: str, status_code: int = 400, code: str = "invitation_error"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def validate_expiry_days(
    raw_value,
    default: int = DEFAULT_INVITATION_EXPIRY_DAYS,
    min_days: int = 1,
    max_days: int = MAX_INVITATION_EXPIRY_DAYS,
) -> int:
    if raw_value is None or raw_value == "":
        return default
    if isinstance(raw_value, bool):
        raise InvitationServiceError(
            f"expires_in_days must be an integer between {min_days} and {max_days}.",
            400,
            "invalid_expires_in_days",
        )
    try:
        days = int(raw_value)
    except (TypeError, ValueError):
        raise InvitationServiceError(
            f"expires_in_days must be an integer between {min_days} and {max_days}.",
            400,
            "invalid_expires_in_days",
        )
    if days < min_days or days > max_days:
        raise InvitationServiceError(
            f"expires_in_days must be between {min_days} and {max_days}.",
            400,
            "invalid_expires_in_days",
        )
    return days


def build_assessment_url(raw_token: str) -> str:
    """Build the candidate test-entry URL from FRONTEND_URL without logging raw_token."""
    base = (
        getattr(settings, "FRONTEND_URL", None)
        or os.getenv("FRONTEND_URL")
        or DEFAULT_FRONTEND_URL
    )
    base = str(base).strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        base = DEFAULT_FRONTEND_URL
    return f"{base}/test/entry?token={quote(raw_token, safe='')}"


def _parse_attempt_uuid(attempt_id) -> uuid.UUID:
    try:
        return uuid.UUID(str(attempt_id or "").strip())
    except (ValueError, TypeError, AttributeError):
        raise InvitationServiceError("Invalid attempt_id.", 400, "invalid_uuid")


def _parse_service_uuid(raw_id, field_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw_id or "").strip())
    except (ValueError, TypeError, AttributeError):
        raise InvitationServiceError(f"Invalid {field_name}.", 400, "invalid_uuid")


def _round_question_count(session_round: SessionRound) -> int:
    if session_round.round_type == RoundType.MCQ:
        return int(session_round.mcq_question_count or 0)
    if session_round.round_type == RoundType.CODING:
        problems = session_round.coding_problems
        return len(problems) if isinstance(problems, list) else 0
    if session_round.round_type == RoundType.INTERVIEW:
        questions = session_round.interview_questions
        return len(questions) if isinstance(questions, list) else 0
    return 0


def _parse_bool_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY_FLAG_VALUES
    return False


def is_legacy_plaintext_tokens_enabled() -> bool:
    """
    Explicit compatibility gate for pre-Phase-3A `ApplicantRoundAttempt` rows
    where `token_hash IS NULL`.

    Reads `settings.ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` first (if defined) and
    otherwise `os.getenv("ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS")`. Defaults
    strictly to `False`.

    Operational consequence when disabled (default):
    Unexpired legacy invitation links stored only in plaintext `access_token`
    with `token_hash IS NULL` will fail closed (401 `invalid_token`) until
    re-issued via `generate_test_links(round_id=...)`.
    """
    sentinel = object()
    setting_val = getattr(settings, LEGACY_PLAINTEXT_TOKENS_SETTING, sentinel)
    if setting_val is not sentinel:
        return _parse_bool_flag(setting_val)
    return _parse_bool_flag(os.getenv(LEGACY_PLAINTEXT_TOKENS_SETTING, ""))


def _looks_like_jwt_token(token: str) -> bool:
    parts = token.split(".")
    return len(parts) == 3 and all(parts) and token.startswith("eyJ")


def hash_invitation_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def derive_token_prefix(raw_token: str) -> str:
    return raw_token[:8]


def make_opaque_access_token(token_prefix: str) -> str:
    """
    Generate a unique, non-authenticating sentinel for the legacy NOT NULL UNIQUE
    ApplicantRoundAttempt.access_token column. Never contains the raw token.
    """
    return f"{HASHED_SENTINEL_PREFIX}{token_prefix}:{uuid.uuid4().hex}"


def get_invitation_status(attempt: ApplicantRoundAttempt, now=None) -> str:
    check_time = now or timezone.now()
    if attempt.token_revoked_at is not None:
        return "revoked"
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return "submitted"
    if attempt.token_expires_at is None or attempt.token_expires_at <= check_time:
        return "expired"
    if attempt.started_at is not None or attempt.status == "in_progress":
        return "in_progress"
    return "invited"


def build_safe_attempt_summary(attempt: ApplicantRoundAttempt) -> Dict[str, object]:
    """Safe metadata summary omitting raw tokens and token_hash."""
    return {
        "attempt_id": str(attempt.id),
        "round_id": str(attempt.round_id),
        "round_name": attempt.round.name if attempt.round_id and attempt.round else "",
        "round_type": attempt.round.round_type if attempt.round_id and attempt.round else "",
        "status": attempt.status,
        "invitation_status": get_invitation_status(attempt),
        "token_prefix": attempt.token_prefix or "",
        "token_expires_at": attempt.token_expires_at.isoformat() if attempt.token_expires_at else None,
        "locked_at": attempt.locked_at.isoformat() if attempt.locked_at else None,
    }


def issue_round_invitation(
    candidate: Candidate,
    session_round: SessionRound,
    expires_in_days: int = DEFAULT_INVITATION_EXPIRY_DAYS,
) -> Tuple[ApplicantRoundAttempt, Optional[str], bool]:
    """
    Create a single-round invitation storing ONLY SHA-256 `token_hash` and `token_prefix`.
    Returns `(attempt, raw_token_once, created)`.

    - If an attempt already exists for `(candidate, session_round)`, returns
      `(existing_attempt, None, False)` without exposing or overwriting any token.
    - Enforces same-session ownership (`candidate.session_id == session_round.session_id`).
    - Transactionally locks the Candidate row (`select_for_update`) and handles
      PostgreSQL unique-constraint races cleanly.
    """
    if str(candidate.session_id) != str(session_round.session_id):
        raise ValueError("Candidate and SessionRound must belong to the same session.")

    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_invitation_token(raw_token)
    token_prefix = derive_token_prefix(raw_token)
    opaque_placeholder = make_opaque_access_token(token_prefix)
    expires_at = timezone.now() + timedelta(days=max(1, int(expires_in_days)))

    try:
        with transaction.atomic():
            Candidate.objects.select_for_update().filter(id=candidate.id).first()
            existing = (
                ApplicantRoundAttempt.objects.select_related("round")
                .filter(candidate=candidate, round=session_round)
                .first()
            )
            if existing is not None:
                return existing, None, False

            attempt = ApplicantRoundAttempt.objects.create(
                candidate=candidate,
                round=session_round,
                access_token=opaque_placeholder,
                token_hash=token_hash,
                token_prefix=token_prefix,
                token_expires_at=expires_at,
                status="pending",
            )
            return attempt, raw_token, True
    except IntegrityError:
        existing = (
            ApplicantRoundAttempt.objects.select_related("round")
            .filter(candidate=candidate, round=session_round)
            .first()
        )
        if existing is not None:
            return existing, None, False
        raise


def revoke_invitation(attempt: ApplicantRoundAttempt, reason: str = "") -> ApplicantRoundAttempt:
    attempt.token_revoked_at = timezone.now()
    attempt.token_revoked_reason = (reason or "Revoked by administrator")[:255]
    attempt.save(update_fields=["token_revoked_at", "token_revoked_reason"])
    return attempt


def issue_bulk_round_invitations(
    candidate_ids: Sequence,
    *,
    session_id,
    round_id,
    expires_in_days: int = DEFAULT_INVITATION_EXPIRY_DAYS,
    rotate_existing: bool = False,
    actor_email: str = "",
) -> List[Dict[str, object]]:
    """
    Issue (or selectively rotate) round invitations for multiple candidates in a
    single session.

    - Validates session_id, round_id, and every candidate_id UUID; dedups
      candidate_ids while preserving input order.
    - Rejects cross-session rounds (400) and `human_interview` rounds (400).
    - Reuses `issue_round_invitation` for new attempts.
    - Calls `resend_round_invitation` ONLY when `rotate_existing=True` and the
      existing attempt is pending (`invited`), `revoked`, or `expired` — NEVER
      rotates `submitted`, locked, or `in_progress` attempts.
    - Returns a list of per-candidate dicts carrying one-time `assessment_url`
      ONLY when newly issued or rotated. Never logs raw tokens.
    """
    session_uuid = _parse_service_uuid(session_id, "session_id")
    round_uuid = _parse_service_uuid(round_id, "round_id")
    days = validate_expiry_days(expires_in_days, default=DEFAULT_INVITATION_EXPIRY_DAYS)

    if not isinstance(candidate_ids, (list, tuple)) or len(candidate_ids) == 0:
        raise InvitationServiceError(
            "candidate_ids must be a non-empty list of candidate UUIDs.",
            400,
            "missing_field",
        )

    deduped_ids: List[uuid.UUID] = []
    seen_ids = set()
    for raw_cid in candidate_ids:
        cid = _parse_service_uuid(raw_cid, "candidate_id")
        if cid not in seen_ids:
            seen_ids.add(cid)
            deduped_ids.append(cid)

    session = Session.objects.filter(id=session_uuid).first()
    if session is None:
        raise InvitationServiceError("Session not found.", 404, "session_not_found")

    session_round = (
        SessionRound.objects.select_related("session")
        .filter(id=round_uuid)
        .first()
    )
    if session_round is None:
        raise InvitationServiceError("Session round not found.", 404, "round_not_found")

    if str(session_round.session_id) != str(session.id):
        raise InvitationServiceError(
            "Round does not belong to the specified session.",
            400,
            "session_mismatch",
        )

    if session_round.round_type == RoundType.HUMAN_INTERVIEW:
        raise InvitationServiceError(
            "Human interview rounds use Interview scheduling rather than assessment invitation links.",
            400,
            "unsupported_round_type",
        )

    duration_minutes = int(session_round.time_limit_minutes or 0)
    question_count = _round_question_count(session_round)
    passing_score = session_round.passing_score
    instructions = session_round.instructions or ""
    base_policy = (
        dict(session_round.proctoring_policy)
        if isinstance(session_round.proctoring_policy, dict)
        else {}
    )
    round_id_str = str(session_round.id)
    round_name = session_round.name or ""
    round_type = session_round.round_type or ""
    should_rotate = rotate_existing is True
    clean_actor = (actor_email or "").strip()[:255]

    candidates_by_id = {
        cand.id: cand
        for cand in Candidate.objects.filter(id__in=deduped_ids, deleted_at__isnull=True)
    }

    results: List[Dict[str, object]] = []
    for cid in deduped_ids:
        candidate = candidates_by_id.get(cid)
        base_entry: Dict[str, object] = {
            "candidate_id": str(cid),
            "name": "",
            "email": "",
            "attempt_id": None,
            "round_id": round_id_str,
            "round_name": round_name,
            "round_type": round_type,
            "token_prefix": "",
            "token_expires_at": None,
            "invitation_status": "skipped",
            "already_issued": False,
            "rotated": False,
            "skipped_reason": "",
            "assessment_url": None,
            "duration_minutes": duration_minutes,
            "question_count": question_count,
            "passing_score": passing_score,
            "instructions": instructions,
            "proctoring_policy": dict(base_policy),
        }

        if candidate is None:
            base_entry["invitation_status"] = "missing"
            base_entry["skipped_reason"] = "candidate_not_found"
            results.append(base_entry)
            continue

        base_entry["name"] = candidate.name or ""
        base_entry["email"] = (candidate.normalized_email or candidate.email or "").strip().lower()

        if str(candidate.session_id) != str(session.id):
            base_entry["skipped_reason"] = "session_mismatch"
            results.append(base_entry)
            continue

        attempt, raw_token_once, created = issue_round_invitation(
            candidate, session_round, expires_in_days=days
        )
        assessment_url: Optional[str] = None
        already_issued = not created
        rotated = False
        skipped_reason = ""

        if created and raw_token_once:
            assessment_url = build_assessment_url(raw_token_once)
        else:
            inv_status = get_invitation_status(attempt)
            if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
                skipped_reason = "attempt_locked"
            elif inv_status == "in_progress":
                skipped_reason = "attempt_in_progress"
            elif should_rotate and inv_status in ("invited", "revoked", "expired"):
                try:
                    attempt, _rotated_raw, rotated_url = resend_round_invitation(
                        attempt.id,
                        expires_in_days=days,
                        reason="Bulk invitation rotation",
                        actor_email=clean_actor,
                    )
                    rotated = True
                    assessment_url = rotated_url
                except InvitationServiceError as exc:
                    skipped_reason = exc.code
            else:
                skipped_reason = "already_issued"

        base_entry.update({
            "attempt_id": str(attempt.id),
            "token_prefix": attempt.token_prefix or "",
            "token_expires_at": attempt.token_expires_at.isoformat() if attempt.token_expires_at else None,
            "invitation_status": get_invitation_status(attempt),
            "already_issued": already_issued,
            "rotated": rotated,
            "skipped_reason": skipped_reason,
            "assessment_url": assessment_url,
        })
        results.append(base_entry)

    return results


def build_invitation_payload(
    attempt: ApplicantRoundAttempt,
    include_raw_token: Optional[str] = None,
) -> Dict[str, object]:
    """
    Canonical invitation representation for admin APIs.
    NEVER returns `access_token` or `token_hash`.
    Includes one-time `raw_token` / `assessment_url` only when explicitly passed.
    """
    candidate = getattr(attempt, "candidate", None)
    session_round = getattr(attempt, "round", None)
    payload: Dict[str, object] = {
        "attempt_id": str(attempt.id),
        "candidate_id": str(attempt.candidate_id),
        "candidate_name": (candidate.name or "") if candidate is not None else "",
        "candidate_email": (
            (candidate.normalized_email or candidate.email or "").strip().lower()
            if candidate is not None
            else ""
        ),
        "session_id": str(session_round.session_id) if session_round is not None else "",
        "round_id": str(attempt.round_id),
        "round_name": session_round.name if session_round is not None else "",
        "round_type": session_round.round_type if session_round is not None else "",
        "invitation_status": get_invitation_status(attempt),
        "token_prefix": attempt.token_prefix or "",
        "token_expires_at": attempt.token_expires_at.isoformat() if attempt.token_expires_at else None,
        "token_revoked_at": attempt.token_revoked_at.isoformat() if attempt.token_revoked_at else None,
        "token_revoked_reason": attempt.token_revoked_reason or "",
        "started_at": attempt.started_at.isoformat() if attempt.started_at else None,
        "deadline_at": attempt.deadline_at.isoformat() if attempt.deadline_at else None,
        "submitted_at": attempt.submitted_at.isoformat() if attempt.submitted_at else None,
        "locked_at": attempt.locked_at.isoformat() if attempt.locked_at else None,
        "status": attempt.status,
    }
    if include_raw_token:
        payload["raw_token"] = include_raw_token
        payload["assessment_url"] = build_assessment_url(include_raw_token)
    return payload


def resend_round_invitation(
    attempt_id,
    *,
    expires_in_days: int = DEFAULT_INVITATION_EXPIRY_DAYS,
    reason: str = "",
    actor_email: str = "",
) -> Tuple[ApplicantRoundAttempt, str, str]:
    """
    Rotate an existing round invitation's token cleanly under row lock.
    - Immediately invalidates the previous token (new SHA-256 hash + opaque sentinel).
    - Clears revocation metadata and resets `token_expires_at`.
    - Rejects deleted candidates (404), human_interview rounds (400), and
      submitted/completed/evaluated/locked attempts (409).
    - Returns `(attempt, raw_token, link)` ONCE ONLY. Never logs raw_token.
    """
    aid = _parse_attempt_uuid(attempt_id)
    days = validate_expiry_days(expires_in_days, default=DEFAULT_INVITATION_EXPIRY_DAYS)
    _ = (reason or "").strip()[:255]
    _ = (actor_email or "").strip()[:255]

    with transaction.atomic():
        attempt = (
            ApplicantRoundAttempt.objects.select_for_update()
            .select_related("candidate", "round", "round__session")
            .filter(id=aid)
            .first()
        )
        if attempt is None:
            raise InvitationServiceError("Invitation attempt not found.", 404, "attempt_not_found")
        if attempt.candidate.deleted_at is not None:
            raise InvitationServiceError("Candidate has been deleted.", 404, "candidate_deleted")
        if str(attempt.candidate.session_id) != str(attempt.round.session_id):
            raise InvitationServiceError("Candidate and round session mismatch.", 403, "session_mismatch")
        if attempt.round.round_type == RoundType.HUMAN_INTERVIEW:
            raise InvitationServiceError(
                "Human interview rounds use Interview scheduling rather than assessment invitation links.",
                400,
                "unsupported_round_type",
            )
        if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
            raise InvitationServiceError(
                "Cannot resend invitation for a submitted, evaluated, or locked attempt.",
                409,
                "attempt_locked",
            )

        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_invitation_token(raw_token)
        token_prefix = derive_token_prefix(raw_token)
        opaque_placeholder = make_opaque_access_token(token_prefix)
        new_expiry = timezone.now() + timedelta(days=days)

        attempt.access_token = opaque_placeholder
        attempt.token_hash = token_hash
        attempt.token_prefix = token_prefix
        attempt.token_revoked_at = None
        attempt.token_revoked_reason = ""
        attempt.token_expires_at = new_expiry
        attempt.save(
            update_fields=[
                "access_token",
                "token_hash",
                "token_prefix",
                "token_revoked_at",
                "token_revoked_reason",
                "token_expires_at",
            ]
        )

    return attempt, raw_token, build_assessment_url(raw_token)


def revoke_round_invitation(
    attempt_id,
    *,
    reason: str = "",
    actor_email: str = "",
) -> ApplicantRoundAttempt:
    """
    Revoke an invitation inside `transaction.atomic()` + `select_for_update()`.
    - Rejects deleted candidates (404) and already-submitted/locked attempts (409).
    - Idempotent when already revoked (preserves original revocation timestamp/reason).
    """
    aid = _parse_attempt_uuid(attempt_id)
    _ = (actor_email or "").strip()[:255]

    with transaction.atomic():
        attempt = (
            ApplicantRoundAttempt.objects.select_for_update()
            .select_related("candidate", "round", "round__session")
            .filter(id=aid)
            .first()
        )
        if attempt is None:
            raise InvitationServiceError("Invitation attempt not found.", 404, "attempt_not_found")
        if attempt.candidate.deleted_at is not None:
            raise InvitationServiceError("Candidate has been deleted.", 404, "candidate_deleted")
        if str(attempt.candidate.session_id) != str(attempt.round.session_id):
            raise InvitationServiceError("Candidate and round session mismatch.", 403, "session_mismatch")
        if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
            raise InvitationServiceError(
                "Cannot revoke invitation for a submitted, evaluated, or locked attempt.",
                409,
                "attempt_locked",
            )
        if attempt.token_revoked_at is not None:
            return attempt
        return revoke_invitation(attempt, reason=reason)


def resolve_attempt_by_token(
    raw_token: Optional[str],
    now=None,
) -> Tuple[Optional[ApplicantRoundAttempt], Optional[Tuple[int, str, str]]]:
    """
    Resolve an ApplicantRoundAttempt from a presented raw invitation token.

    1. Primary path (all newly issued invitations): compute SHA-256 and match
       against `token_hash` (verified in constant time with `hmac.compare_digest`).
       Never compares against `access_token` for rows where `token_hash IS NOT NULL`
       or where `access_token` starts with `hashed:`.
    2. Strictly separated from JWTs: JWT-shaped tokens (including
       `portal_assessment_launch` JWTs) are immediately rejected with `invalid_token`
       without querying `token_hash` or legacy `access_token`.
    3. Explicitly gated legacy fallback (`ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS`,
       default `False`): ONLY when enabled and no hashed match exists, check rows
       where `token_hash IS NULL` by plaintext `access_token`, rejecting `hashed:`
       sentinels and verifying exact byte equality with `hmac.compare_digest`.
       Operational consequence when disabled (default): pre-Phase-3A unexpired
       links with `token_hash IS NULL` stop working until re-issued via
       `generate_test_links(round_id=...)`.

    Always checks revocation, expiration, and same-session integrity.
    """
    if not raw_token or not isinstance(raw_token, str):
        return None, (401, "missing_token", "Missing test access token")
    cleaned = raw_token.strip()
    if not cleaned:
        return None, (401, "missing_token", "Missing test access token")

    # Never allow JWTs (e.g., portal_assessment_launch or seeker auth JWTs) to
    # authenticate via the invitation-token resolver.
    if _looks_like_jwt_token(cleaned):
        return None, (401, "invalid_token", "Invalid access token")

    token_digest = hash_invitation_token(cleaned)
    qs = ApplicantRoundAttempt.objects.select_related(
        "candidate", "round", "round__session", "round__session__company"
    )

    attempt = qs.filter(token_hash=token_digest).first()
    if attempt is not None and not (
        isinstance(attempt.token_hash, str)
        and hmac.compare_digest(attempt.token_hash, token_digest)
    ):
        attempt = None

    if attempt is None and is_legacy_plaintext_tokens_enabled():
        # Explicitly gated legacy compatibility path: strictly scoped to rows
        # where token_hash IS NULL and access_token is not a `hashed:` sentinel.
        if not cleaned.startswith(HASHED_SENTINEL_PREFIX):
            legacy_candidate = qs.filter(token_hash__isnull=True, access_token=cleaned).first()
            if (
                legacy_candidate is not None
                and legacy_candidate.token_hash is None
                and isinstance(legacy_candidate.access_token, str)
                and not legacy_candidate.access_token.startswith(HASHED_SENTINEL_PREFIX)
                and hmac.compare_digest(
                    legacy_candidate.access_token.encode("utf-8"),
                    cleaned.encode("utf-8"),
                )
            ):
                attempt = legacy_candidate

    if attempt is None:
        return None, (401, "invalid_token", "Invalid access token")

    if str(attempt.candidate.session_id) != str(attempt.round.session_id):
        return None, (403, "session_mismatch", "Attempt does not belong to a valid session")

    if attempt.token_revoked_at is not None:
        return None, (401, "token_revoked", "Test access token has been revoked")

    check_time = now or timezone.now()
    if attempt.token_expires_at is None or attempt.token_expires_at <= check_time:
        return None, (401, "token_expired", "Test access token has expired")

    return attempt, None


def compute_submission_digest(payload) -> str:
    """Canonical SHA-256 digest used to distinguish idempotent retries from conflicts."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_locked_or_idempotent(
    attempt: ApplicantRoundAttempt,
    idempotency_key: Optional[str],
    payload_digest: str,
) -> Tuple[str, Optional[str]]:
    """
    Evaluate single-attempt lock & idempotency status on a row-locked attempt.
    Returns:
      ("proceed", None) — first valid submission may proceed
      ("replay", None)  — exact idempotent retry of the already-saved submission
      ("conflict", msg) — already submitted/locked or conflicting idempotency key/payload
    """
    clean_key = (str(idempotency_key).strip()[:128] if idempotency_key else "") or None
    saved_meta = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
    saved_digest = saved_meta.get("_submission_digest")

    is_closed = (attempt.locked_at is not None) or (attempt.status in SUBMITTED_STATUSES)
    if not is_closed:
        return "proceed", None

    if clean_key and attempt.submission_idempotency_key and clean_key == attempt.submission_idempotency_key:
        if saved_digest and saved_digest == payload_digest:
            return "replay", None
        return "conflict", "Idempotency key was already used with a different submission payload."

    return "conflict", "This assessment attempt has already been submitted and locked."


def session_has_dependent_round_records(session) -> Dict[str, int]:
    """
    Count recruitment records tied to a session's SessionRound rows that would be
    cascade-deleted or invalidated if rounds were destructively replaced.
    Returns an empty dict when no dependent records exist.
    """
    round_ids = list(SessionRound.objects.filter(session=session).values_list("id", flat=True))
    if not round_ids:
        return {}
    attempts_qs = ApplicantRoundAttempt.objects.filter(round_id__in=round_ids)
    attempt_count = attempts_qs.count()
    submitted_count = attempts_qs.filter(
        Q(locked_at__isnull=False) | Q(status__in=SUBMITTED_STATUSES)
    ).count()
    consent_count = ProctoringConsent.objects.filter(attempt__round_id__in=round_ids).count()
    recording_count = ProctoringRecording.objects.filter(attempt__round_id__in=round_ids).count()
    counts = {
        "attempts": attempt_count,
        "submitted_attempts": submitted_count,
        "proctoring_consents": consent_count,
        "proctoring_recordings": recording_count,
    }
    return counts if any(counts.values()) else {}


def build_advisory_result_note(score: Optional[float], passing_score: Optional[int]) -> Dict[str, object]:
    """Read-only advisory status — never triggers hiring, rejection, or stage transitions."""
    if score is None:
        advisory = "pending_verification"
    elif passing_score is not None and score >= passing_score:
        advisory = "meets_threshold"
    else:
        advisory = "below_threshold"
    return {
        "advisory_status": advisory,
        "passing_score": passing_score,
        "human_review_required": True,
        "auto_decision_applied": False,
    }
