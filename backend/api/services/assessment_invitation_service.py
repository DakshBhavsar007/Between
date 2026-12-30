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
from typing import Dict, Optional, Tuple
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
    SessionRound,
)

HASHED_SENTINEL_PREFIX = "hashed:"
DEFAULT_INVITATION_EXPIRY_DAYS = 7
LEGACY_PLAINTEXT_TOKENS_SETTING = "ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS"
_TRUTHY_FLAG_VALUES = frozenset({"1", "true", "yes", "on"})
SUBMITTED_STATUSES = frozenset({"submitted", "completed", "evaluated"})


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
