"""
Phase 3B — Recruiter-Controlled Assessment Result Release & Human Review Service
────────────────────────────────────────────────────────────────────────────────
Migration-free implementation built directly on existing models:
- ApplicantRoundAttempt (`status` + `autosaved_payload["_result_release"]`)
- VerificationReview (append-only review record)
- RecruitmentEmailLog (linked outbound delivery log with redacted HTML)
- AdminAuditLog (append-only audit log — zero tokens, passwords, full code, or secrets)

Core guarantees:
- Submission (`submitted`) is NEVER treated as `evaluated` or `released`.
- Candidate-facing endpoints expose ONLY recruiter-approved feedback (and numeric
  score ONLY when `include_score=True`) after explicit `approve_result_release()`.
- AI interview internal summaries, recommendations, transcripts, hiring likelihood,
  and internal CandidateNotes are NEVER returned to candidates.
- Unverified coding submissions (`coding_score is None` or `verified != True`)
  cannot be marked evaluated or released as verified results.
- Two-phase email claim under PostgreSQL `select_for_update()` prevents duplicate
  emails across concurrent requests without holding DB locks over HTTP I/O.
- Failed email delivery preserves `release_state = "released"` with
  `email_status = "failed"` (surfaced in `failed_email_delivery` queue) so a safe
  retry can run without false success reporting.
- Zero automatic hiring, rejection, pipeline advancement, or submission emails.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from html import escape as html_escape
import logging
from typing import Dict, List, Optional, Tuple
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
import httpx

from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    JobApplication,
    Notification,
    RecruitmentEmailLog,
    VerificationReview,
)
from api.services.candidate_pipeline_service import (
    ELIGIBLE_ASSIGNEE_ROLES,
    MANAGE_ROLES,
)
from api.services.email_service import (
    _clean_subject,
    build_between_email_html,
    send_email,
    send_email_with_metadata,
)
from api.services.recruitment_email_service import redact_tokens_in_text
from api.services.zeptomail_backend import mask_email, sanitize_error_text

logger = logging.getLogger(__name__)

_DEFAULT_SEND_EMAIL = send_email

RELEASE_ROLES = MANAGE_ROLES               # super_admin, admin, hiring_manager
EVALUATE_ROLES = ELIGIBLE_ASSIGNEE_ROLES   # super_admin, admin, hiring_manager, reviewer

DEFAULT_STALE_SENDING_MINUTES = 10
STALE_SENDING_THRESHOLD_MINUTES = int(getattr(settings, "RESULT_EMAIL_STALE_MINUTES", DEFAULT_STALE_SENDING_MINUTES))
VALID_RECONCILE_RESOLUTIONS = frozenset({"mark_sent", "mark_failed_for_retry"})

MAX_FEEDBACK_CHARS = 2000
MAX_REASON_CHARS = 500
VALID_BUCKETS = frozenset({
    "pending_evaluation",
    "pending_review",
    "ready_for_release",
    "released",
    "failed_email_delivery",
})


def get_stale_sending_threshold_minutes() -> int:
    """Read RESULT_EMAIL_STALE_MINUTES dynamically so override_settings works in tests."""
    try:
        val = int(getattr(settings, "RESULT_EMAIL_STALE_MINUTES", DEFAULT_STALE_SENDING_MINUTES))
    except (TypeError, ValueError):
        val = DEFAULT_STALE_SENDING_MINUTES
    return max(1, val)


def is_email_sending_stale(meta: dict, now=None) -> bool:
    """Return True iff email_status == 'sending' and age from email_claimed_at exceeds threshold."""
    if not isinstance(meta, dict) or meta.get("email_status") != "sending":
        return False
    claimed_raw = meta.get("email_claimed_at")
    if not claimed_raw:
        # A 'sending' claim without a timestamp (legacy/crash) is treated as stale for reconciliation.
        return True
    if isinstance(claimed_raw, datetime):
        claimed_dt = claimed_raw
    else:
        claimed_dt = parse_datetime(str(claimed_raw))
    if claimed_dt is None:
        return True
    if timezone.is_naive(claimed_dt):
        claimed_dt = timezone.make_aware(claimed_dt, dt_timezone.utc)
    current_time = now or timezone.now()
    if timezone.is_naive(current_time):
        current_time = timezone.make_aware(current_time, dt_timezone.utc)
    return (current_time - claimed_dt) > timedelta(minutes=get_stale_sending_threshold_minutes())


def _dispatch_result_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    default_provider: str,
) -> dict:
    """
    Call send_email_with_metadata() in production while staying 100% compatible
    with existing tests that patch `assessment_result_release_service.send_email`.
    """
    if send_email is not _DEFAULT_SEND_EMAIL:
        ok = bool(send_email(
            to_email=to_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
        ))
        return {
            "ok": ok,
            "outcome": "sent" if ok else "failed",
            "provider": default_provider,
            "provider_request_id": "",
            "error": "" if ok else "Email backend returned failure",
        }
    return send_email_with_metadata(
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )


class ResultReleaseError(Exception):
    def __init__(self, message: str, status_code: int = 400, code: str = "release_error", data: Optional[dict] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.data = data or {}


def validate_attempt_uuid(raw_id: str, label: str = "attempt_id") -> str:
    try:
        return str(uuid.UUID(str(raw_id or "").strip()))
    except (ValueError, TypeError, AttributeError):
        raise ResultReleaseError(f"Invalid {label}.", 400, "invalid_uuid")


def _clean_text(val, max_len: int) -> str:
    return (str(val).strip()[:max_len] if val is not None else "")


def _clean_idem_key(val) -> Optional[str]:
    cleaned = str(val).strip()[:128] if val is not None else ""
    return cleaned or None


def get_release_meta(attempt: ApplicantRoundAttempt) -> dict:
    payload = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
    meta = payload.get("_result_release")
    return dict(meta) if isinstance(meta, dict) else {}


def _is_coding_verified(attempt: ApplicantRoundAttempt) -> bool:
    rt = attempt.round.round_type if attempt.round_id and attempt.round else ""
    if rt != "coding":
        return True
    if attempt.coding_score is None:
        return False
    payload = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
    if payload.get("_coding_verification_status") == "pending_verification":
        return False
    subs = attempt.coding_submissions if isinstance(attempt.coding_submissions, list) else []
    if subs and any(isinstance(s, dict) and not s.get("verified", False) for s in subs):
        return False
    return True


def _has_evaluable_result(attempt: ApplicantRoundAttempt) -> Tuple[bool, str]:
    """Check whether an attempt has a verifiable result eligible for recruiter evaluation."""
    if attempt.status not in ("submitted", "completed", "evaluated"):
        return False, "Attempt has not been submitted yet."
    rt = attempt.round.round_type if attempt.round_id and attempt.round else ""
    if rt == "coding":
        if not _is_coding_verified(attempt):
            return False, "Unverified coding submissions cannot be marked evaluated or released as verified results."
        return True, ""
    if rt == "mcq":
        payload = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
        if attempt.mcq_score is None or payload.get("_mock_verification_status") == "unverified":
            return False, "MCQ attempt has no verified server-computed score."
        return True, ""
    if rt == "interview":
        if attempt.interview_score is None and not (attempt.interview_summary or "").strip():
            return False, "AI interview has no completed evaluation summary yet."
        return True, ""
    if rt == "human_interview":
        if attempt.human_interview_score is None and not (attempt.human_interview_notes or "").strip():
            return False, "Human interview has no recorded evaluation or notes yet."
        return True, ""
    return False, f"Unsupported round type '{rt}' for result release."


def compute_release_state(attempt: ApplicantRoundAttempt) -> str:
    """
    Derive the authoritative lifecycle state without redundant DB columns:
      - pending_evaluation : submitted/completed but not yet verified/evaluated
      - evaluated          : recruiter marked evaluated (or rejected release awaiting re-review)
      - pending_release    : evaluated and queued for release approval
      - released           : explicitly approved for candidate release
      - release_failed     : approved/released, outbound email delivery failed (retryable)
    """
    meta = get_release_meta(attempt)
    stored_state = meta.get("release_state")
    email_status = meta.get("email_status", "not_sent")

    if stored_state == "released":
        if email_status in ("failed", "unknown_delivery") or is_email_sending_stale(meta):
            return "release_failed"
        return "released"

    if attempt.status == "evaluated":
        if stored_state == "pending_release":
            return "pending_release"
        return "evaluated"

    return "pending_evaluation"


def compute_queue_bucket(attempt: ApplicantRoundAttempt) -> str:
    """Map an attempt to one of the 5 Admin Review Queue buckets."""
    state = compute_release_state(attempt)
    if state == "release_failed":
        return "failed_email_delivery"
    if state == "released":
        return "released"
    if state == "pending_release":
        return "ready_for_release"
    if state == "evaluated":
        return "pending_review"
    return "pending_evaluation"


def is_attempt_released_to_candidate(attempt: Optional[ApplicantRoundAttempt]) -> bool:
    """
    Strict Phase 3B candidate-facing release boundary:
    Returns True ONLY after explicit recruiter approval (`release_state == "released"`).
    Neither `submitted` nor `evaluated` nor a past `result_announcement_date` bypasses this.
    """
    if attempt is None:
        return False
    meta = get_release_meta(attempt)
    return meta.get("release_state") == "released"


def get_candidate_released_payload(attempt: Optional[ApplicantRoundAttempt]) -> dict:
    """
    Return the ONLY assessment fields safe to expose to a candidate.
    Never exposes internal AI summaries, recommendations, hiring likelihood,
    transcripts, internal notes, or unapproved numeric scores.
    """
    if not is_attempt_released_to_candidate(attempt):
        return {
            "result_released": False,
            "score": None,
            "feedback": None,
            "released_at": None,
        }
    meta = get_release_meta(attempt)
    include_score = bool(meta.get("include_score", False))
    score = None
    if include_score:
        rt = attempt.round.round_type if attempt.round_id and attempt.round else ""
        if rt == "mcq":
            score = attempt.mcq_score
        elif rt == "coding" and _is_coding_verified(attempt):
            score = attempt.coding_score
        elif rt == "interview":
            score = attempt.interview_score
        elif rt == "human_interview":
            score = attempt.human_interview_score
    return {
        "result_released": True,
        "score": score,
        "feedback": meta.get("approved_feedback") or None,
        "released_at": meta.get("approved_at"),
    }


def _write_audit(
    actor_email: str,
    actor_role: str,
    action: str,
    attempt: ApplicantRoundAttempt,
    previous_state: str,
    new_state: str,
    ip_address: str = "",
    reason: str = "",
    idempotency_key: Optional[str] = None,
    email_outcome: str = "",
    extra: Optional[dict] = None,
):
    """Append-only AdminAuditLog write excluding tokens, passwords, full code, and secrets."""
    details = {
        "candidate_id": str(attempt.candidate_id),
        "session_id": str(attempt.round.session_id) if attempt.round_id and attempt.round else "",
        "round_id": str(attempt.round_id),
        "round_type": attempt.round.round_type if attempt.round_id and attempt.round else "",
        "attempt_id": str(attempt.id),
        "previous_release_state": previous_state,
        "new_release_state": new_state,
    }
    if reason:
        details["reason"] = reason[:MAX_REASON_CHARS]
    if idempotency_key:
        details["idempotency_key"] = idempotency_key[:128]
    if email_outcome:
        details["email_outcome"] = email_outcome[:64]
    if extra:
        # Callers must pass only safe metadata scalars.
        details.update(extra)
    AdminAuditLog.objects.create(
        admin_email=actor_email,
        admin_role=actor_role,
        action=action,
        target_type="assessment_attempt",
        target_id=str(attempt.id),
        details=details,
        ip_address=(ip_address or "")[:45],
        timestamp=timezone.now(),
    )


def _load_locked_attempt(attempt_id: str, session_id: Optional[str] = None) -> ApplicantRoundAttempt:
    aid = validate_attempt_uuid(attempt_id, "attempt_id")
    qs = ApplicantRoundAttempt.objects.select_for_update().select_related(
        "candidate",
        "candidate__session",
        "round",
        "round__session",
        "round__session__company",
    )
    attempt = qs.filter(id=aid).first()
    if attempt is None:
        raise ResultReleaseError("Assessment attempt not found.", 404, "attempt_not_found")
    if str(attempt.candidate.session_id) != str(attempt.round.session_id):
        raise ResultReleaseError("Assessment attempt session ownership mismatch.", 403, "session_mismatch")
    if session_id:
        sid = validate_attempt_uuid(session_id, "session_id")
        if str(attempt.round.session_id) != sid:
            raise ResultReleaseError("Assessment attempt does not belong to the requested session.", 404, "attempt_not_found")
    return attempt


def _safe_coding_summary(attempt: ApplicantRoundAttempt) -> dict:
    """Summarize coding submissions WITHOUT exposing full candidate code in audit/list payloads."""
    subs = attempt.coding_submissions if isinstance(attempt.coding_submissions, list) else []
    payload = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
    verified = _is_coding_verified(attempt)
    return {
        "submission_count": len(subs),
        "verified": verified,
        "verification_status": (
            "verified"
            if verified and attempt.coding_score is not None
            else (payload.get("_coding_verification_status") or "pending_verification")
        ),
        "client_reported_passed_count": payload.get("_coding_client_reported_passed", 0),
        "problems": [
            {
                "slug": str(s.get("slug") or "")[:120],
                "language": str(s.get("language") or "")[:32],
                "verified": bool(s.get("verified", False)),
                "verification_status": str(s.get("verification_status") or "pending_verification"),
                "client_reported_all_passed": bool(s.get("client_reported_all_passed", False)),
            }
            for s in subs
            if isinstance(s, dict)
        ],
    }


def serialize_review_summary(attempt: ApplicantRoundAttempt) -> dict:
    meta = get_release_meta(attempt)
    state = compute_release_state(attempt)
    bucket = compute_queue_bucket(attempt)
    rt = attempt.round.round_type if attempt.round else ""
    primary_score = None
    if rt == "mcq":
        primary_score = attempt.mcq_score
    elif rt == "coding":
        primary_score = attempt.coding_score if _is_coding_verified(attempt) else None
    elif rt == "interview":
        primary_score = attempt.interview_score
    elif rt == "human_interview":
        primary_score = attempt.human_interview_score
    return {
        "attempt_id": str(attempt.id),
        "candidate_id": str(attempt.candidate_id),
        "candidate_name": attempt.candidate.name or "Unnamed Candidate",
        "candidate_email": attempt.candidate.email or "",
        "session_id": str(attempt.round.session_id),
        "session_name": attempt.round.session.name if attempt.round.session else "",
        "job_title": attempt.round.session.job_title if attempt.round.session else "",
        "round_id": str(attempt.round_id),
        "round_number": attempt.round.round_number,
        "round_name": attempt.round.name,
        "round_type": rt,
        "attempt_status": attempt.status,
        "submitted_at": attempt.submitted_at.isoformat() if attempt.submitted_at else None,
        "locked_at": attempt.locked_at.isoformat() if attempt.locked_at else None,
        "release_state": state,
        "queue_bucket": bucket,
        "score": primary_score,
        "coding_verified": _is_coding_verified(attempt) if rt == "coding" else None,
        "email_status": meta.get("email_status", "not_sent"),
        "email_sent_at": meta.get("email_sent_at"),
        "email_claimed_at": meta.get("email_claimed_at"),
        "stale_sending": is_email_sending_stale(meta),
        "email_provider_request_id": meta.get("email_provider_request_id", ""),
        "email_attempt_count": int(meta.get("email_attempt_count", 0) or 0),
        "email_idempotency_key": meta.get("email_idempotency_key") or "",
        "email_last_error": meta.get("email_last_error", ""),
        "approved_by": meta.get("approved_by", ""),
        "approved_at": meta.get("approved_at"),
        "last_decision": meta.get("last_decision", ""),
        "human_review_required": True,
        "auto_decision_applied": False,
    }


def serialize_review_detail(attempt: ApplicantRoundAttempt) -> dict:
    """Authorized admin review detail (omits raw tokens, token_hash, and GPS coordinates)."""
    base = serialize_review_summary(attempt)
    meta = get_release_meta(attempt)
    payload = attempt.autosaved_payload if isinstance(attempt.autosaved_payload, dict) else {}
    rt = attempt.round.round_type if attempt.round else ""
    evaluable, block_reason = _has_evaluable_result(attempt)

    ver_reviews = [
        {
            "id": str(r.id),
            "reviewer_email": r.reviewer_email,
            "reviewer_role": r.reviewer_role,
            "verdict": r.verdict,
            "ai_concern_note": r.ai_concern_note or "",
            "internal_notes": r.internal_notes or "",
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in VerificationReview.objects.filter(attempt=attempt).order_by("-created_at")[:50]
    ]
    email_logs = [
        {
            "id": str(l.id),
            "recipient_email": l.recipient_email,
            "subject": l.subject,
            "status": l.status,
            "provider": l.provider,
            "provider_request_id": l.provider_request_id or "",
            "delivery_outcome": (l.metadata or {}).get("delivery_outcome", "") if isinstance(l.metadata, dict) else "",
            "error_summary": l.error_summary,
            "sent_by": l.sent_by,
            "is_test_send": l.is_test_send,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in RecruitmentEmailLog.objects.filter(attempt=attempt).order_by("-created_at")[:50]
    ]

    return {
        **base,
        "candidate_pipeline_stage": attempt.candidate.pipeline_stage,
        "candidate_status": attempt.candidate.status,
        "passing_score": attempt.round.passing_score,
        "token_prefix": attempt.token_prefix or "",
        "evaluable": evaluable,
        "evaluation_block_reason": block_reason,
        "mcq": {
            "score": attempt.mcq_score,
            "correct_count": payload.get("_mcq_correct_count"),
            "total_served": len(attempt.mcq_questions_served or []),
            "answers_count": len(attempt.mcq_answers or {}) if isinstance(attempt.mcq_answers, dict) else 0,
            "mock_verification_status": payload.get("_mock_verification_status"),
        } if rt == "mcq" else None,
        "coding": _safe_coding_summary(attempt) if rt == "coding" else None,
        "ai_interview": {
            "score": attempt.interview_score,
            "summary": attempt.interview_summary or "",
            "recommendation_advisory": attempt.interview_recommendation or "",
            "hiring_likelihood_advisory": attempt.interview_hiring_likelihood or "",
            "transcript": (attempt.interview_transcript or [])[:30],
            "advisory_only": True,
        } if rt == "interview" else None,
        "human_interview": {
            "score": attempt.human_interview_score,
            "notes": attempt.human_interview_notes or "",
            "scheduled_at": attempt.human_interview_scheduled_at.isoformat() if attempt.human_interview_scheduled_at else None,
            "meeting_url": attempt.human_interview_meeting_url or "",
        } if rt == "human_interview" else None,
        "release": {
            "release_state": compute_release_state(attempt),
            "approved_by": meta.get("approved_by", ""),
            "approved_role": meta.get("approved_role", ""),
            "approved_at": meta.get("approved_at"),
            "approval_reason": meta.get("approval_reason", ""),
            "approved_feedback": meta.get("approved_feedback", ""),
            "include_score": bool(meta.get("include_score", False)),
            "evaluated_by": meta.get("evaluated_by", ""),
            "evaluated_at": meta.get("evaluated_at"),
            "last_decision": meta.get("last_decision", ""),
            "rejected_by": meta.get("rejected_by", ""),
            "rejected_at": meta.get("rejected_at"),
            "rejected_reason": meta.get("rejected_reason", ""),
            "email_status": meta.get("email_status", "not_sent"),
            "email_sent_at": meta.get("email_sent_at"),
            "email_claimed_at": meta.get("email_claimed_at"),
            "stale_sending": is_email_sending_stale(meta),
            "email_provider_request_id": meta.get("email_provider_request_id", ""),
            "email_attempt_count": int(meta.get("email_attempt_count", 0) or 0),
            "email_idempotency_key": meta.get("email_idempotency_key") or "",
            "original_email_idempotency_key": meta.get("original_email_idempotency_key") or "",
            "email_reconciled_by": meta.get("email_reconciled_by", ""),
            "email_reconciled_at": meta.get("email_reconciled_at"),
            "email_reconcile_reason": meta.get("email_reconcile_reason", ""),
            "email_last_error": meta.get("email_last_error", ""),
            "email_log_id": meta.get("email_log_id", ""),
        },
        "verification_reviews": ver_reviews,
        "email_logs": email_logs,
    }


def manual_verify_coding_attempt(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    score: float,
    note: str = "",
    confirmed: bool = False,
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> ApplicantRoundAttempt:
    """
    Phase 3E manual human review path for unverified coding submissions
    (`coding_score=None`, `verification_status="pending_verification"`).
    Never executes candidate code, never auto-releases, never auto-emails,
    and never advances the candidate pipeline.
    """
    if actor_role not in EVALUATE_ROLES:
        raise ResultReleaseError("Insufficient permissions to verify coding submissions.", 403, "forbidden")
    if confirmed is not True:
        raise ResultReleaseError("Explicit reviewer confirmation is required.", 400, "confirmation_required")
    clean_note = _clean_text(note, MAX_REASON_CHARS)
    if not clean_note:
        raise ResultReleaseError("A manual verification note is required.", 400, "note_required")

    try:
        numeric_score = float(score)
    except (ValueError, TypeError):
        raise ResultReleaseError("score must be a number between 0 and 100.", 400, "invalid_score")
    if isinstance(score, bool) or numeric_score != numeric_score or numeric_score < 0 or numeric_score > 100:
        raise ResultReleaseError("score must be a number between 0 and 100.", 400, "invalid_score")

    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        if attempt.candidate.deleted_at is not None:
            raise ResultReleaseError("Candidate record has been deleted.", 404, "candidate_deleted")
        if attempt.round.round_type != "coding":
            raise ResultReleaseError("Manual coding verification applies only to coding rounds.", 400, "wrong_round_type")
        if attempt.status not in ("submitted", "completed", "evaluated"):
            raise ResultReleaseError("Coding attempt has not been submitted yet.", 409, "not_submitted")
        meta = get_release_meta(attempt)
        prev_state = compute_release_state(attempt)
        if meta.get("release_state") in ("pending_release", "released") or prev_state in ("pending_release", "released"):
            raise ResultReleaseError(
                "Result is pending release or already released and cannot be modified.",
                409,
                "release_locked",
            )
        raw_subs = attempt.coding_submissions if isinstance(attempt.coding_submissions, list) else []
        valid_subs = [sub for sub in raw_subs if isinstance(sub, dict)]
        if not valid_subs:
            raise ResultReleaseError("No coding submissions exist to verify.", 409, "empty_submissions")

        now = timezone.now()
        updated_subs = []
        for sub in valid_subs:
            item = dict(sub)
            item["verified"] = True
            item["verification_status"] = "manually_verified"
            item["verified_by"] = actor_email
            item["verified_at"] = now.isoformat()
            updated_subs.append(item)

        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        payload["_coding_verification_status"] = "manually_verified"
        payload["_coding_verified_by"] = actor_email
        payload["_coding_verified_at"] = now.isoformat()
        payload["_coding_manual_note"] = clean_note

        attempt.coding_submissions = updated_subs
        attempt.coding_score = round(numeric_score, 2)
        attempt.overall_score = round(numeric_score, 2)
        attempt.autosaved_payload = payload
        attempt.save(update_fields=["coding_submissions", "coding_score", "overall_score", "autosaved_payload"])

        VerificationReview.objects.create(
            attempt=attempt,
            reviewer_email=actor_email,
            reviewer_role=actor_role,
            verdict="verified_clean",
            internal_notes=f"Manual coding verification ({attempt.coding_score}%): {clean_note}",
        )
        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action="coding_manually_verified",
            attempt=attempt,
            previous_state=prev_state,
            new_state=compute_release_state(attempt),
            ip_address=ip_address,
            reason=clean_note,
            extra={"coding_score": attempt.coding_score},
        )
        return attempt


def mark_attempt_evaluated(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    note: str = "",
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> ApplicantRoundAttempt:
    if actor_role not in EVALUATE_ROLES:
        raise ResultReleaseError("Insufficient permissions to evaluate assessments.", 403, "forbidden")

    clean_note = _clean_text(note, MAX_REASON_CHARS)
    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        meta = get_release_meta(attempt)
        prev_state = compute_release_state(attempt)

        if meta.get("release_state") == "released":
            raise ResultReleaseError("Result has already been released and cannot be re-evaluated here.", 409, "already_released")

        ok, block_msg = _has_evaluable_result(attempt)
        if not ok:
            raise ResultReleaseError(block_msg, 409, "not_evaluable")

        now = timezone.now()
        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        meta["release_state"] = "pending_release"
        meta["evaluated_by"] = actor_email
        meta["evaluated_role"] = actor_role
        meta["evaluated_at"] = now.isoformat()
        meta["evaluation_note"] = clean_note
        payload["_result_release"] = meta

        attempt.status = "evaluated"
        attempt.autosaved_payload = payload
        attempt.save(update_fields=["status", "autosaved_payload"])

        VerificationReview.objects.create(
            attempt=attempt,
            reviewer_email=actor_email,
            reviewer_role=actor_role,
            verdict="verified_clean",
            internal_notes=clean_note or "Marked evaluated by authorized reviewer.",
        )
        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action="assessment_marked_evaluated",
            attempt=attempt,
            previous_state=prev_state,
            new_state="pending_release",
            ip_address=ip_address,
            reason=clean_note,
        )
        return attempt


def _emit_result_released_notification(attempt: ApplicantRoundAttempt) -> None:
    """Create a single neutral, deduplicated seeker notification on fresh result release."""
    try:
        app = (
            JobApplication.objects.select_related("seeker")
            .filter(
                candidate_id=attempt.candidate_id,
                session_id=attempt.round.session_id,
                seeker__isnull=False,
            )
            .first()
        )
        if app is None or app.seeker_id is None:
            return
        round_name = (attempt.round.name or "Assessment").strip()
        title = f"Result Released: {round_name}"[:255]
        message = (
            f"Recruiter-approved results for {round_name} are now available in your application."
        )
        link = f"/jobs/applications?app_id={app.id}"
        if not Notification.objects.filter(
            seeker_id=app.seeker_id,
            title=title,
            link=link,
        ).exists():
            Notification.objects.create(
                seeker_id=app.seeker_id,
                type="status_updated",
                title=title,
                message=message,
                link=link,
            )
    except Exception as notif_err:
        logger.warning(
            "Result released notification failed (attempt=%s): %s",
            getattr(attempt, "id", ""),
            type(notif_err).__name__,
        )


def approve_result_release(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    confirmed: bool = False,
    approved_feedback: str = "",
    include_score: bool = False,
    reason: str = "",
    idempotency_key: Optional[str] = None,
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> Tuple[ApplicantRoundAttempt, bool]:
    """
    Explicit recruiter approval to release an evaluated, verified assessment result.
    Does NOT send email automatically and does NOT advance pipeline stages.
    """
    if actor_role not in RELEASE_ROLES:
        raise ResultReleaseError("Only super_admin or hiring_manager can approve result releases.", 403, "forbidden")
    if confirmed is not True:
        raise ResultReleaseError("Explicit recruiter confirmation (confirmed=true) is required.", 400, "confirmation_required")

    clean_feedback = _clean_text(approved_feedback, MAX_FEEDBACK_CHARS)
    clean_reason = _clean_text(reason, MAX_REASON_CHARS)
    clean_idem = _clean_idem_key(idempotency_key)

    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        meta = get_release_meta(attempt)
        prev_state = compute_release_state(attempt)

        if meta.get("release_state") == "released":
            if clean_idem and meta.get("release_idempotency_key") == clean_idem:
                return attempt, True
            raise ResultReleaseError(
                "This assessment result has already been approved and released.",
                409,
                "already_released",
            )

        if attempt.status != "evaluated":
            raise ResultReleaseError(
                "Assessment must be explicitly marked evaluated before release. Submitted attempts cannot be released directly.",
                409,
                "not_evaluated",
            )

        ok, block_msg = _has_evaluable_result(attempt)
        if not ok:
            raise ResultReleaseError(block_msg, 409, "unverified_result")

        now = timezone.now()
        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        meta["release_state"] = "released"
        meta["last_decision"] = "approved"
        meta["approved_by"] = actor_email
        meta["approved_role"] = actor_role
        meta["approved_at"] = now.isoformat()
        meta["approval_reason"] = clean_reason
        meta["approved_feedback"] = clean_feedback
        meta["include_score"] = bool(include_score)
        meta["release_idempotency_key"] = clean_idem
        meta.setdefault("email_status", "not_sent")
        meta.setdefault("email_attempt_count", 0)
        payload["_result_release"] = meta

        attempt.autosaved_payload = payload
        attempt.save(update_fields=["autosaved_payload"])

        VerificationReview.objects.create(
            attempt=attempt,
            reviewer_email=actor_email,
            reviewer_role=actor_role,
            verdict="verified_clean",
            internal_notes=clean_reason or "Approved result release.",
        )
        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action="assessment_result_release_approved",
            attempt=attempt,
            previous_state=prev_state,
            new_state="released",
            ip_address=ip_address,
            reason=clean_reason,
            idempotency_key=clean_idem,
            extra={"include_score": bool(include_score), "has_feedback": bool(clean_feedback)},
        )
        released_attempt = attempt

    # Emit neutral in-app notification strictly after commit on fresh approval only.
    _emit_result_released_notification(released_attempt)
    return released_attempt, False


def reject_result_release(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    reason: str = "",
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> ApplicantRoundAttempt:
    if actor_role not in RELEASE_ROLES:
        raise ResultReleaseError("Only super_admin or hiring_manager can reject result releases.", 403, "forbidden")
    clean_reason = _clean_text(reason, MAX_REASON_CHARS)
    if not clean_reason:
        raise ResultReleaseError("A documented reason is required to reject a result release.", 400, "reason_required")

    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        meta = get_release_meta(attempt)
        prev_state = compute_release_state(attempt)

        if meta.get("release_state") == "released":
            raise ResultReleaseError("Already-released results cannot be rejected retroactively.", 409, "already_released")

        now = timezone.now()
        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        new_state = "evaluated" if attempt.status == "evaluated" else "pending_evaluation"
        meta["release_state"] = new_state
        meta["last_decision"] = "rejected"
        meta["rejected_by"] = actor_email
        meta["rejected_role"] = actor_role
        meta["rejected_at"] = now.isoformat()
        meta["rejected_reason"] = clean_reason
        payload["_result_release"] = meta

        attempt.autosaved_payload = payload
        attempt.save(update_fields=["autosaved_payload"])

        VerificationReview.objects.create(
            attempt=attempt,
            reviewer_email=actor_email,
            reviewer_role=actor_role,
            verdict="needs_followup",
            internal_notes=f"Release rejected: {clean_reason}",
        )
        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action="assessment_result_release_rejected",
            attempt=attempt,
            previous_state=prev_state,
            new_state=new_state,
            ip_address=ip_address,
            reason=clean_reason,
        )
        return attempt


def _build_approved_result_email(attempt: ApplicantRoundAttempt, meta: dict) -> Tuple[str, str, str]:
    """
    Build a neutral, recruiter-approved candidate result email.
    Excludes internal AI summaries, recommendations, transcripts, and notes.
    """
    candidate = attempt.candidate
    session = attempt.round.session
    company_name = session.company.name if session.company and session.company.name else "Between"
    round_name = attempt.round.name
    job_title = session.job_title
    cand_name = candidate.name or "Candidate"

    subject = _clean_subject(f"Assessment Update — {round_name} for {job_title} at {company_name}")
    parts_html = [
        f"<p>Hi <strong>{html_escape(cand_name, quote=True)}</strong>,</p>",
        f"<p>Our team has reviewed your <strong>{html_escape(round_name, quote=True)}</strong> submission for the "
        f"<strong>{html_escape(job_title, quote=True)}</strong> role at <strong>{html_escape(company_name, quote=True)}</strong>.</p>",
    ]
    parts_text = [
        f"Hi {cand_name},",
        "",
        f"Our team has reviewed your {round_name} submission for the {job_title} role at {company_name}.",
    ]

    released = get_candidate_released_payload(attempt)
    if released["score"] is not None:
        score_val = released["score"]
        parts_html.append(
            f"<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;\">"
            f"<p style=\"margin:0;font-size:13px;color:#475569;\"><strong>Released Score:</strong> "
            f"{html_escape(str(score_val), quote=True)}%</p></div>"
        )
        parts_text.append(f"Released Score: {score_val}%")

    approved_feedback = (released["feedback"] or "").strip()
    if approved_feedback:
        safe_fb = html_escape(approved_feedback, quote=True).replace("\n", "<br/>")
        parts_html.append(
            f"<div style=\"background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin:16px 0;\">"
            f"<p style=\"margin:0 0 6px;font-size:12px;font-weight:700;color:#475569;text-transform:uppercase;\">Reviewer Feedback</p>"
            f"<p style=\"margin:0;\">{safe_fb}</p></div>"
        )
        parts_text.extend(["", "Reviewer Feedback:", approved_feedback])

    disclaimer = (
        "Please note that assessment results are one part of a holistic human review and do not represent "
        "an automatic hiring or rejection decision. We will reach out separately regarding next steps."
    )
    parts_html.append(f"<p style=\"font-size:13px;color:#475569;\">{html_escape(disclaimer, quote=True)}</p>")
    parts_text.extend(["", disclaimer])

    frontend_url = (getattr(settings, "FRONTEND_URL", "https://between.indevs.in") or "").rstrip("/")
    full_html = build_between_email_html(
        title=html_escape(round_name, quote=True),
        subtitle=html_escape(f"{job_title} — {company_name}", quote=True),
        body_content_html="".join(parts_html),
        cta_text="View Application",
        cta_url=f"{frontend_url}/jobs/applications" if frontend_url.startswith("http") else None,
        badge_text="Assessment Update",
    )
    return subject[:255], full_html, "\n".join(parts_text)


def send_approved_result_email(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    confirmed: bool = False,
    idempotency_key: Optional[str] = None,
    session_id: Optional[str] = None,
    ip_address: str = "",
    confirm_possible_duplicate: bool = False,
    override_reason: str = "",
) -> Tuple[dict, bool, int]:
    """
    Two-phase atomic email dispatch for an already-released assessment result.
    - Phase 1 (locked): validate state, enforce duplicate-send & unknown-delivery
      protections, record email_claimed_at, preserve original_email_idempotency_key,
      and claim `sending`.
    - Phase 2 (unlocked HTTP): invoke send_email_with_metadata() (or patched send_email()).
    - Phase 3 (locked): record RecruitmentEmailLog (including provider_request_id) +
      AdminAuditLog + final `sent`/`failed`/`unknown_delivery` while preserving
      `release_state = "released"`.

    Returns `(summary_dict, idempotent_replay, http_status)`.
    """
    if actor_role not in RELEASE_ROLES:
        raise ResultReleaseError("Only super_admin or hiring_manager can send candidate result emails.", 403, "forbidden")
    if confirmed is not True:
        raise ResultReleaseError("Explicit recruiter confirmation (confirmed=true) is required to send email.", 400, "confirmation_required")

    clean_idem = _clean_idem_key(idempotency_key)
    clean_override_reason = _clean_text(override_reason, MAX_REASON_CHARS)
    provider = (getattr(settings, "EMAIL_PROVIDER", "brevo") or "brevo").strip().lower()
    is_duplicate_override = False

    # Phase 1: Claim dispatch under PostgreSQL row lock (no HTTP inside lock).
    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        meta = get_release_meta(attempt)
        if meta.get("release_state") != "released":
            raise ResultReleaseError(
                "Result must be approved and released before sending candidate email.",
                409,
                "not_released",
            )

        email_status = meta.get("email_status", "not_sent")
        if email_status == "sent":
            if clean_idem and meta.get("email_idempotency_key") == clean_idem:
                return (
                    {
                        "attempt_id": str(attempt.id),
                        "release_state": "released",
                        "email_status": "sent",
                        "email_log_id": meta.get("email_log_id", ""),
                        "provider": provider,
                        "provider_request_id": meta.get("email_provider_request_id", ""),
                        "email_idempotency_key": meta.get("email_idempotency_key") or "",
                        "original_email_idempotency_key": meta.get("original_email_idempotency_key") or "",
                        "idempotent_replay": True,
                    },
                    True,
                    200,
                )
            raise ResultReleaseError(
                "The approved result email has already been sent for this attempt.",
                409,
                "email_already_sent",
            )

        if email_status == "sending":
            stale = is_email_sending_stale(meta)
            msg = (
                "Result email claim is stale and delivery outcome is unverified. "
                "Verify delivery in Zoho and reconcile via reconcile-email before retrying."
                if stale
                else "Result email delivery is already in progress for this attempt."
            )
            raise ResultReleaseError(
                msg,
                409,
                "email_in_progress",
                data={
                    "stale_sending": stale,
                    "email_claimed_at": meta.get("email_claimed_at"),
                },
            )

        if email_status == "unknown_delivery":
            if not (confirm_possible_duplicate is True and clean_override_reason):
                raise ResultReleaseError(
                    "Previous email delivery outcome is unknown after timeout. Verify in Zoho "
                    "and reconcile via reconcile-email, or explicitly pass "
                    "confirm_possible_duplicate=true with a non-empty override_reason.",
                    409,
                    "email_delivery_unknown",
                    data={
                        "email_status": "unknown_delivery",
                        "email_claimed_at": meta.get("email_claimed_at"),
                        "email_provider_request_id": meta.get("email_provider_request_id", ""),
                    },
                )
            is_duplicate_override = True

        to_email = (attempt.candidate.email or "").strip().lower()
        if not to_email or "@" not in to_email:
            raise ResultReleaseError("Candidate does not have a valid email address.", 400, "invalid_recipient")

        to_name = (attempt.candidate.name or "Candidate").strip()
        subject, html_body, text_body = _build_approved_result_email(attempt, meta)

        existing_original = meta.get("original_email_idempotency_key") or meta.get("email_idempotency_key")
        if existing_original:
            meta["original_email_idempotency_key"] = existing_original
        elif clean_idem:
            meta["original_email_idempotency_key"] = clean_idem

        if clean_idem:
            meta["email_idempotency_key"] = clean_idem
        elif existing_original:
            meta["email_idempotency_key"] = existing_original

        now_claim = timezone.now()
        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        meta["email_status"] = "sending"
        meta["email_claimed_at"] = now_claim.isoformat()
        meta["email_attempt_count"] = int(meta.get("email_attempt_count", 0)) + 1
        meta["email_last_error"] = ""
        payload["_result_release"] = meta
        attempt.autosaved_payload = payload
        attempt.save(update_fields=["autosaved_payload"])

        if is_duplicate_override:
            _write_audit(
                actor_email=actor_email,
                actor_role=actor_role,
                action="assessment_result_email_duplicate_override",
                attempt=attempt,
                previous_state="release_failed",
                new_state="release_failed",
                ip_address=ip_address,
                reason=clean_override_reason,
                idempotency_key=meta.get("email_idempotency_key") or None,
                email_outcome="duplicate_override_claimed",
                extra={
                    "original_email_idempotency_key": meta.get("original_email_idempotency_key") or "",
                    "confirm_possible_duplicate": True,
                },
            )

        candidate_id = attempt.candidate_id
        session_obj_id = attempt.round.session_id
        round_obj_id = attempt.round_id
        attempt_uuid = attempt.id
        active_idem_key = meta.get("email_idempotency_key") or ""
        original_idem_key = meta.get("original_email_idempotency_key") or ""

    # Phase 2: Send outside DB lock via Zoho CPaaS / Brevo email_service.
    api_key = getattr(settings, "ZOHO_CPAAS_API_KEY", "") or ""
    try:
        send_result = _dispatch_result_email(
            to_email=to_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            default_provider=provider,
        )
    except Exception as exc:
        safe_err = sanitize_error_text(str(exc), api_key)[:255]
        is_timeout = isinstance(exc, httpx.TimeoutException) and not isinstance(
            exc, (httpx.ConnectTimeout, httpx.PoolTimeout)
        )
        exc_outcome = getattr(exc, "outcome", None)
        if exc_outcome not in ("failed", "unknown"):
            exc_outcome = "unknown" if is_timeout else "failed"
        send_result = {
            "ok": False,
            "outcome": exc_outcome,
            "provider": provider,
            "provider_request_id": sanitize_error_text(
                str(getattr(exc, "provider_request_id", "") or ""), api_key
            )[:128],
            "error": safe_err,
        }

    outcome = send_result.get("outcome")
    if outcome not in ("sent", "failed", "unknown"):
        outcome = "sent" if send_result.get("ok") else "failed"
    ok = bool(send_result.get("ok")) and outcome == "sent"
    effective_provider = str(send_result.get("provider") or provider).strip()[:40]
    provider_request_id = sanitize_error_text(
        str(send_result.get("provider_request_id") or ""), api_key
    )[:128]
    raw_err = sanitize_error_text(str(send_result.get("error") or ""), api_key)[:255]
    if ok:
        err_summary = ""
    elif outcome == "unknown":
        err_summary = "Delivery outcome unknown after timeout"
    else:
        err_summary = raw_err or "Email backend returned failure"

    # Phase 3: Persist honest outcome while preserving `release_state = "released"`.
    with transaction.atomic():
        attempt = _load_locked_attempt(str(attempt_uuid))
        meta = get_release_meta(attempt)
        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        now = timezone.now()

        log_metadata = {
            "release_email": True,
            "attempt_id": str(attempt.id),
            "delivery_outcome": outcome,
            "idempotency_key": active_idem_key,
            "original_idempotency_key": original_idem_key,
        }
        if outcome == "unknown" and raw_err:
            log_metadata["provider_error"] = raw_err[:200]
        if is_duplicate_override:
            log_metadata["duplicate_override"] = True

        log_row = RecruitmentEmailLog.objects.create(
            recipient_email=to_email,
            recipient_name=to_name[:255],
            candidate_id=candidate_id,
            session_id=session_obj_id,
            round_id=round_obj_id,
            attempt=attempt,
            template_type="custom",
            template_slug="assessment_result_release",
            subject=subject,
            rendered_html=redact_tokens_in_text(html_body),
            status="sent" if ok else "failed",
            provider=effective_provider,
            provider_request_id=provider_request_id,
            error_summary=err_summary[:255],
            metadata=log_metadata,
            sent_by=actor_email,
            is_test_send=False,
            created_at=now,
        )

        # Guard: if an admin concurrently reconciled this attempt to `sent`, never downgrade it.
        if meta.get("email_status") == "sent":
            if provider_request_id and not meta.get("email_provider_request_id"):
                meta["email_provider_request_id"] = provider_request_id
                payload["_result_release"] = meta
                attempt.autosaved_payload = payload
                attempt.save(update_fields=["autosaved_payload"])
            _write_audit(
                actor_email=actor_email,
                actor_role=actor_role,
                action="assessment_result_email_late_outcome_ignored",
                attempt=attempt,
                previous_state="released",
                new_state="released",
                ip_address=ip_address,
                idempotency_key=active_idem_key or None,
                email_outcome=outcome,
                extra={
                    "email_log_id": str(log_row.id),
                    "provider": effective_provider,
                    "provider_request_id": provider_request_id,
                    "preserved_status": "sent",
                },
            )
            return (
                {
                    "attempt_id": str(attempt_uuid),
                    "release_state": "released",
                    "effective_state": "released",
                    "email_status": "sent",
                    "delivery_outcome": outcome,
                    "email_log_id": str(log_row.id),
                    "provider": effective_provider,
                    "provider_request_id": meta.get("email_provider_request_id", ""),
                    "email_claimed_at": meta.get("email_claimed_at"),
                    "email_idempotency_key": meta.get("email_idempotency_key") or "",
                    "original_email_idempotency_key": meta.get("original_email_idempotency_key") or "",
                    "error": "",
                    "idempotent_replay": False,
                    "reconciled_concurrently": True,
                },
                False,
                200,
            )

        meta["email_log_id"] = str(log_row.id)
        if provider_request_id:
            meta["email_provider_request_id"] = provider_request_id

        if ok:
            meta["email_status"] = "sent"
            meta["email_sent_at"] = now.isoformat()
            meta["email_last_error"] = ""
            final_state = "released"
            http_status = 200
            audit_action = "assessment_result_email_sent"
        elif outcome == "unknown":
            meta["email_status"] = "unknown_delivery"
            meta["email_last_error"] = err_summary[:255]
            final_state = "release_failed"
            http_status = 504
            audit_action = "assessment_result_email_unknown"
            logger.warning(
                "Result release email delivery unknown (attempt=%s, to=%s): %s",
                attempt.id,
                mask_email(to_email),
                err_summary[:120],
            )
        else:
            meta["email_status"] = "failed"
            meta["email_last_error"] = err_summary[:255]
            final_state = "release_failed"
            http_status = 502
            audit_action = "assessment_result_email_failed"
            logger.warning(
                "Result release email failed (attempt=%s, to=%s): %s",
                attempt.id,
                mask_email(to_email),
                err_summary[:120],
            )

        payload["_result_release"] = meta
        attempt.autosaved_payload = payload
        attempt.save(update_fields=["autosaved_payload"])

        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action=audit_action,
            attempt=attempt,
            previous_state="released",
            new_state=final_state,
            ip_address=ip_address,
            reason=clean_override_reason if is_duplicate_override else "",
            idempotency_key=active_idem_key or None,
            email_outcome=outcome,
            extra={
                "email_log_id": str(log_row.id),
                "provider": effective_provider,
                "provider_request_id": provider_request_id,
                "original_email_idempotency_key": original_idem_key,
                "duplicate_override": is_duplicate_override,
            },
        )

    return (
        {
            "attempt_id": str(attempt_uuid),
            "release_state": "released",
            "effective_state": final_state,
            "email_status": meta["email_status"],
            "delivery_outcome": outcome,
            "email_log_id": str(log_row.id),
            "provider": effective_provider,
            "provider_request_id": provider_request_id,
            "email_claimed_at": meta.get("email_claimed_at"),
            "email_idempotency_key": active_idem_key,
            "original_email_idempotency_key": original_idem_key,
            "error": "" if ok else err_summary[:255],
            "idempotent_replay": False,
        },
        False,
        http_status,
    )


def reconcile_email_delivery(
    attempt_id: str,
    actor_email: str,
    actor_role: str,
    resolution: str,
    reason: str,
    provider_request_id: str = "",
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> ApplicantRoundAttempt:
    """
    Explicitly reconcile an ambiguous/stuck/failed result email after checking Zoho logs.
    - RELEASE_ROLES only (super_admin, admin, hiring_manager).
    - `resolution` in {"mark_sent", "mark_failed_for_retry"}.
    - Mandatory non-empty `reason`.
    - Allowed ONLY when release_state == "released" and email_status in
      ("sending", "unknown_delivery", "failed").
    """
    if actor_role not in RELEASE_ROLES:
        raise ResultReleaseError(
            "Only super_admin or hiring_manager can reconcile candidate result email delivery.",
            403,
            "forbidden",
        )

    clean_resolution = str(resolution or "").strip().lower()
    if clean_resolution not in VALID_RECONCILE_RESOLUTIONS:
        raise ResultReleaseError(
            "Invalid resolution. Must be 'mark_sent' or 'mark_failed_for_retry'.",
            400,
            "invalid_resolution",
        )

    clean_reason = _clean_text(reason, MAX_REASON_CHARS)
    if not clean_reason:
        raise ResultReleaseError(
            "A documented reason is required to reconcile email delivery.",
            400,
            "reason_required",
        )

    api_key = getattr(settings, "ZOHO_CPAAS_API_KEY", "") or ""
    clean_req_id = sanitize_error_text(str(provider_request_id or ""), api_key)[:128] if provider_request_id else ""

    with transaction.atomic():
        attempt = _load_locked_attempt(attempt_id, session_id=session_id)
        meta = get_release_meta(attempt)
        if meta.get("release_state") != "released":
            raise ResultReleaseError(
                "Result must be approved and released before reconciling email delivery.",
                409,
                "not_released",
            )

        prev_email_status = meta.get("email_status", "not_sent")
        if prev_email_status not in ("sending", "unknown_delivery", "failed"):
            raise ResultReleaseError(
                f"Cannot reconcile email delivery from status '{prev_email_status}'.",
                409,
                "invalid_email_state",
            )

        prev_effective_state = compute_release_state(attempt)
        now = timezone.now()

        if clean_resolution == "mark_sent":
            meta["email_status"] = "sent"
            meta["email_sent_at"] = now.isoformat()
            meta["email_last_error"] = ""
            if clean_req_id:
                meta["email_provider_request_id"] = clean_req_id
            new_effective_state = "released"
            email_outcome = "reconciled_sent"
        else:
            meta["email_status"] = "failed"
            meta["email_last_error"] = f"Reconciled as not sent: {clean_reason}"[:255]
            new_effective_state = "release_failed"
            email_outcome = "reconciled_failed_for_retry"

        meta["email_reconciled_by"] = actor_email
        meta["email_reconciled_at"] = now.isoformat()
        meta["email_reconcile_reason"] = clean_reason

        payload = dict(attempt.autosaved_payload) if isinstance(attempt.autosaved_payload, dict) else {}
        payload["_result_release"] = meta
        attempt.autosaved_payload = payload
        attempt.save(update_fields=["autosaved_payload"])

        _write_audit(
            actor_email=actor_email,
            actor_role=actor_role,
            action="assessment_result_email_reconciled",
            attempt=attempt,
            previous_state=prev_effective_state,
            new_state=new_effective_state,
            ip_address=ip_address,
            reason=clean_reason,
            idempotency_key=meta.get("email_idempotency_key") or None,
            email_outcome=email_outcome,
            extra={
                "resolution": clean_resolution,
                "previous_email_status": prev_email_status,
                "new_email_status": meta["email_status"],
                "provider_request_id": meta.get("email_provider_request_id", ""),
            },
        )
        return attempt


def get_attempt_review_history(attempt_id: str, session_id: Optional[str] = None) -> dict:
    aid = validate_attempt_uuid(attempt_id, "attempt_id")
    qs = ApplicantRoundAttempt.objects.select_related("candidate", "round", "round__session")
    if session_id:
        sid = validate_attempt_uuid(session_id, "session_id")
        qs = qs.filter(round__session_id=sid)
    attempt = qs.filter(id=aid).first()
    if not attempt:
        raise ResultReleaseError("Assessment attempt not found.", 404, "attempt_not_found")

    audits = [
        {
            "source": "audit_log",
            "id": str(a.id),
            "action": a.action,
            "actor_email": a.admin_email,
            "actor_role": a.admin_role,
            "details": a.details or {},
            "timestamp": a.timestamp.isoformat() if a.timestamp else None,
        }
        for a in AdminAuditLog.objects.filter(target_id=str(attempt.id)).order_by("-timestamp")[:100]
    ]
    reviews = [
        {
            "source": "verification_review",
            "id": str(r.id),
            "verdict": r.verdict,
            "actor_email": r.reviewer_email,
            "actor_role": r.reviewer_role,
            "note": r.internal_notes or "",
            "timestamp": r.created_at.isoformat() if r.created_at else None,
        }
        for r in VerificationReview.objects.filter(attempt=attempt).order_by("-created_at")[:100]
    ]
    emails = [
        {
            "source": "email_log",
            "id": str(e.id),
            "status": e.status,
            "recipient_email": e.recipient_email,
            "actor_email": e.sent_by,
            "error_summary": e.error_summary or "",
            "provider": e.provider or "",
            "provider_request_id": e.provider_request_id or "",
            "delivery_outcome": (e.metadata or {}).get("delivery_outcome", "") if isinstance(e.metadata, dict) else "",
            "timestamp": e.created_at.isoformat() if e.created_at else None,
        }
        for e in RecruitmentEmailLog.objects.filter(attempt=attempt).order_by("-created_at")[:100]
    ]
    combined = sorted(
        audits + reviews + emails,
        key=lambda x: x.get("timestamp") or "",
        reverse=True,
    )
    return {
        "attempt_id": str(attempt.id),
        "release_state": compute_release_state(attempt),
        "items": combined,
    }
