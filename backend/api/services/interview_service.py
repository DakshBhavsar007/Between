"""
Human Interview Scheduling & Structured Feedback Service (Phase 3L)
───────────────────────────────────────────────────────────────────
Centralizes:
- Interview listing with soft-deleted candidate exclusion and clean pagination
- Transactional, idempotent scheduling with strict validation and overlap conflict
  detection for both candidate and interviewer
- Rescheduling preserving an immutable history trail (cancels prior slot, creates
  linked rescheduled record) with optimistic locking & idempotency
- Safe status/detail updates with explicit transition checks
- Audited cancellations requiring a non-trivial reason
- Internal-only structured interviewer feedback upserted by JWT actor identity

Invariants:
- Never auto-transitions candidate pipeline stage, hires, or rejects.
- Strict https:// validation for meeting URLs (rejects http://, javascript:, data:, etc.).
- Feedback is always marked is_internal=True and never exposed to candidates.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
import math
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from api.models import (
    AdminAuditLog,
    AdminUser,
    Candidate,
    Interview,
    InterviewFeedback,
    InterviewMode,
    InterviewRecommendation,
    InterviewStatus,
    SessionRound,
)

ACTIVE_STATUSES = frozenset({
    InterviewStatus.SCHEDULED.value,
    InterviewStatus.RESCHEDULED.value,
})
ALL_STATUSES = frozenset(choice[0] for choice in InterviewStatus.choices)
VALID_MODES = frozenset(choice[0] for choice in InterviewMode.choices)
VALID_RECOMMENDATIONS = frozenset(choice[0] for choice in InterviewRecommendation.choices)
RECOMMENDATION_ORDER = tuple(choice[0] for choice in InterviewRecommendation.choices)

MANAGE_ROLES = frozenset({"super_admin", "admin", "hiring_manager"})
ELIGIBLE_INTERVIEWER_ROLES = frozenset({"super_admin", "admin", "hiring_manager", "reviewer"})

ALLOWED_STATUS_TRANSITIONS: Dict[str, frozenset] = {
    InterviewStatus.SCHEDULED.value: frozenset({
        InterviewStatus.COMPLETED.value,
        InterviewStatus.NO_SHOW.value,
        InterviewStatus.CANCELLED.value,
    }),
    InterviewStatus.RESCHEDULED.value: frozenset({
        InterviewStatus.COMPLETED.value,
        InterviewStatus.NO_SHOW.value,
        InterviewStatus.CANCELLED.value,
    }),
    InterviewStatus.COMPLETED.value: frozenset(),
    InterviewStatus.CANCELLED.value: frozenset(),
    InterviewStatus.NO_SHOW.value: frozenset(),
}

MIN_DURATION_MINUTES = 10
MAX_DURATION_MINUTES = 480
MIN_CANCEL_REASON_LENGTH = 5
MAX_ROUND_LABEL_LENGTH = 120
MAX_TIMEZONE_LENGTH = 64
MAX_URL_LENGTH = 500
MAX_LOCATION_LENGTH = 255
MAX_NAME_LENGTH = 255
MAX_EMAIL_LENGTH = 255
MAX_REASON_LENGTH = 1000
MAX_TEXT_LENGTH = 5000
MAX_IDEMPOTENCY_KEY_LENGTH = 128


class InterviewServiceError(Exception):
    """Domain error with explicit HTTP status code and machine-readable code."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "interview_error",
        details: Optional[dict] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details


def _validate_uuid(raw_value: Any, field_name: str = "id") -> str:
    text = str(raw_value or "").strip()
    try:
        return str(uuid.UUID(text))
    except (ValueError, TypeError, AttributeError):
        raise InterviewServiceError(f"Invalid UUID for {field_name}.", 400, "invalid_uuid")


def _normalize_email(email: Any) -> str:
    if email is None:
        return ""
    if not isinstance(email, str):
        raise InterviewServiceError("Email must be a string.", 400, "invalid_email")
    return email.strip().lower()


def _validate_optional_email(email: Any, field_name: str = "interviewer_email") -> str:
    norm = _normalize_email(email)
    if not norm:
        return ""
    if len(norm) > MAX_EMAIL_LENGTH:
        raise InterviewServiceError(
            f"{field_name} exceeds maximum length of {MAX_EMAIL_LENGTH}.",
            400,
            "invalid_email",
        )
    try:
        validate_email(norm)
    except DjangoValidationError:
        raise InterviewServiceError(f"Invalid email address for {field_name}.", 400, "invalid_email")
    return norm


def _validate_text(value: Any, field_name: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InterviewServiceError(f"{field_name} must be a string.", 400, f"invalid_{field_name}")
    text = value.strip()
    if len(text) > max_length:
        raise InterviewServiceError(
            f"{field_name} exceeds maximum length of {max_length} characters.",
            400,
            f"invalid_{field_name}",
        )
    return text


def _validate_timezone(raw_tz: Any) -> str:
    if raw_tz is None:
        return "Asia/Kolkata"
    if not isinstance(raw_tz, str):
        raise InterviewServiceError("timezone_name must be a string.", 400, "invalid_timezone")
    tz_name = raw_tz.strip() or "Asia/Kolkata"
    if len(tz_name) > MAX_TIMEZONE_LENGTH:
        raise InterviewServiceError("Invalid timezone_name.", 400, "invalid_timezone")
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise InterviewServiceError(f"Unknown timezone '{tz_name}'.", 400, "invalid_timezone")
    return tz_name


def _validate_scheduled_at(raw_value: Any, timezone_name: str, *, must_be_future: bool = True) -> datetime:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise InterviewServiceError("scheduled_at must be a valid ISO-8601 datetime string.", 400, "invalid_scheduled_at")
    dt = parse_datetime(raw_value.strip())
    if dt is None:
        raise InterviewServiceError("scheduled_at must be a valid ISO-8601 datetime string.", 400, "invalid_scheduled_at")
    if dt.tzinfo is None or dt.utcoffset() is None:
        dt = dt.replace(tzinfo=ZoneInfo(timezone_name))
    dt_utc = dt.astimezone(dt_timezone.utc)
    if must_be_future and dt_utc <= timezone.now():
        raise InterviewServiceError(
            "scheduled_at must be in the future.",
            400,
            "past_scheduled_at",
        )
    return dt_utc


def _validate_duration(raw_value: Any) -> int:
    if isinstance(raw_value, bool) or raw_value is None:
        raise InterviewServiceError(
            f"duration_minutes must be an integer between {MIN_DURATION_MINUTES} and {MAX_DURATION_MINUTES}.",
            400,
            "invalid_duration",
        )
    if isinstance(raw_value, int):
        val = raw_value
    elif isinstance(raw_value, str) and raw_value.strip().isdigit():
        val = int(raw_value.strip())
    else:
        raise InterviewServiceError(
            f"duration_minutes must be an integer between {MIN_DURATION_MINUTES} and {MAX_DURATION_MINUTES}.",
            400,
            "invalid_duration",
        )
    if val < MIN_DURATION_MINUTES or val > MAX_DURATION_MINUTES:
        raise InterviewServiceError(
            f"duration_minutes must be between {MIN_DURATION_MINUTES} and {MAX_DURATION_MINUTES}.",
            400,
            "invalid_duration",
        )
    return val


def _validate_mode(raw_mode: Any) -> str:
    if not isinstance(raw_mode, str):
        raise InterviewServiceError("Invalid interview mode.", 400, "invalid_mode")
    mode = raw_mode.strip().lower()
    if mode not in VALID_MODES:
        raise InterviewServiceError(
            f"Invalid interview mode '{mode}'. Must be one of: {', '.join(sorted(VALID_MODES))}.",
            400,
            "invalid_mode",
        )
    return mode


def _validate_https_url(raw_url: Any, *, allow_empty: bool = True) -> str:
    if raw_url is None:
        if allow_empty:
            return ""
        raise InterviewServiceError("meeting_url must be a valid https:// URL.", 400, "invalid_meeting_url")
    if not isinstance(raw_url, str):
        raise InterviewServiceError("meeting_url must be a string.", 400, "invalid_meeting_url")
    url = raw_url.strip()
    if not url:
        if allow_empty:
            return ""
        raise InterviewServiceError("meeting_url must be a valid https:// URL.", 400, "invalid_meeting_url")
    if len(url) > MAX_URL_LENGTH:
        raise InterviewServiceError(
            f"meeting_url exceeds maximum length of {MAX_URL_LENGTH} characters.",
            400,
            "invalid_meeting_url",
        )
    if "\\" in url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise InterviewServiceError("meeting_url contains invalid characters.", 400, "invalid_meeting_url")
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise InterviewServiceError("meeting_url is malformed.", 400, "invalid_meeting_url")
    if parsed.scheme.lower() != "https":
        raise InterviewServiceError("meeting_url must use https://.", 400, "invalid_meeting_url")
    if not parsed.netloc or not parsed.hostname:
        raise InterviewServiceError("meeting_url must include a valid hostname.", 400, "invalid_meeting_url")
    if parsed.username is not None or parsed.password is not None:
        raise InterviewServiceError("meeting_url must not contain embedded credentials.", 400, "invalid_meeting_url")
    return url


def _safe_meeting_url_for_output(raw_url: Optional[str]) -> str:
    if not raw_url:
        return ""
    try:
        return _validate_https_url(raw_url, allow_empty=True)
    except InterviewServiceError:
        return ""


def _validate_mode_requirements(mode: str, meeting_url: str, location: str) -> None:
    if mode == InterviewMode.IN_PERSON.value and not location.strip():
        raise InterviewServiceError(
            "location is required for in_person interviews.",
            400,
            "missing_location",
        )
    if mode == InterviewMode.VIDEO.value and meeting_url:
        _validate_https_url(meeting_url, allow_empty=False)


def _validate_expected_version(raw_value: Any) -> Optional[int]:
    if raw_value is None or raw_value == "":
        return None
    if isinstance(raw_value, bool):
        raise InterviewServiceError("expected_version must be a positive integer.", 400, "invalid_version")
    if isinstance(raw_value, int):
        val = raw_value
    elif isinstance(raw_value, str) and raw_value.strip().isdigit():
        val = int(raw_value.strip())
    else:
        raise InterviewServiceError("expected_version must be a positive integer.", 400, "invalid_version")
    if val < 1:
        raise InterviewServiceError("expected_version must be a positive integer.", 400, "invalid_version")
    return val


def _validate_idempotency_key(raw_value: Any) -> Optional[str]:
    if raw_value is None:
        return None
    if not isinstance(raw_value, str):
        raise InterviewServiceError("idempotency_key must be a string.", 400, "invalid_idempotency_key")
    key = raw_value.strip()
    if not key:
        return None
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise InterviewServiceError(
            f"idempotency_key exceeds maximum length of {MAX_IDEMPOTENCY_KEY_LENGTH}.",
            400,
            "invalid_idempotency_key",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise InterviewServiceError("idempotency_key contains invalid control characters.", 400, "invalid_idempotency_key")
    return key


def _validate_score(raw_value: Any) -> Optional[float]:
    if raw_value is None or raw_value == "":
        return None
    if isinstance(raw_value, bool):
        raise InterviewServiceError("score must be a finite number between 0 and 100.", 400, "invalid_score")
    try:
        val = float(raw_value)
    except (ValueError, TypeError):
        raise InterviewServiceError("score must be a finite number between 0 and 100.", 400, "invalid_score")
    if not math.isfinite(val) or val < 0.0 or val > 100.0:
        raise InterviewServiceError("score must be a finite number between 0 and 100.", 400, "invalid_score")
    return val


def _resolve_interviewer(
    interviewer_id: Any,
    interviewer_email: Any,
    interviewer_name: Any,
) -> Tuple[Optional[AdminUser], str, str]:
    clean_name = _validate_text(interviewer_name, "interviewer_name", MAX_NAME_LENGTH)
    clean_id = str(interviewer_id or "").strip() if interviewer_id is not None else ""
    if clean_id:
        valid_id = _validate_uuid(clean_id, "interviewer_id")
        admin_user = AdminUser.objects.filter(id=valid_id).first()
        if not admin_user:
            raise InterviewServiceError("Interviewer AdminUser not found.", 404, "interviewer_not_found")
        if not admin_user.is_active:
            raise InterviewServiceError("Cannot assign an inactive admin user as interviewer.", 400, "interviewer_inactive")
        if admin_user.role not in ELIGIBLE_INTERVIEWER_ROLES:
            raise InterviewServiceError(
                f"Role '{admin_user.role}' is not eligible to conduct interviews.",
                400,
                "interviewer_role_not_eligible",
            )
        return (
            admin_user,
            _normalize_email(admin_user.email),
            clean_name or admin_user.full_name or admin_user.email,
        )

    norm_email = _validate_optional_email(interviewer_email, "interviewer_email")
    if norm_email:
        admin_user = AdminUser.objects.filter(email__iexact=norm_email).first()
        if admin_user:
            if not admin_user.is_active:
                raise InterviewServiceError("Cannot assign an inactive admin user as interviewer.", 400, "interviewer_inactive")
            if admin_user.role not in ELIGIBLE_INTERVIEWER_ROLES:
                raise InterviewServiceError(
                    f"Role '{admin_user.role}' is not eligible to conduct interviews.",
                    400,
                    "interviewer_role_not_eligible",
                )
            return (
                admin_user,
                _normalize_email(admin_user.email),
                clean_name or admin_user.full_name or admin_user.email,
            )
        return None, norm_email, clean_name

    return None, "", clean_name


def _write_audit_log(
    *,
    actor_email: str,
    actor_role: str,
    action: str,
    target_id: str,
    details: dict,
    ip_address: str = "",
) -> None:
    AdminAuditLog.objects.create(
        admin_email=(actor_email or "unknown")[:255],
        admin_role=(actor_role or "unknown")[:50],
        action=action[:100],
        target_type="interview",
        target_id=str(target_id)[:255],
        details=details,
        ip_address=(ip_address or "")[:45],
    )


def _check_interview_conflicts(
    *,
    candidate_id: Any,
    interviewer_email: str,
    new_start: datetime,
    duration_minutes: int,
    exclude_interview_id: Any = None,
) -> None:
    new_end = new_start + timedelta(minutes=duration_minutes)
    match_q = Q(candidate_id=candidate_id)
    if interviewer_email:
        match_q |= Q(interviewer_email__iexact=interviewer_email)

    qs = (
        Interview.objects.filter(
            match_q,
            status__in=ACTIVE_STATUSES,
            candidate__deleted_at__isnull=True,
            scheduled_at__lt=new_end,
            scheduled_at__gte=new_start - timedelta(minutes=MAX_DURATION_MINUTES),
        )
        .order_by("scheduled_at", "id")
    )
    if exclude_interview_id is not None:
        qs = qs.exclude(id=exclude_interview_id)

    for existing in qs:
        ex_start = existing.scheduled_at.astimezone(dt_timezone.utc)
        ex_end = ex_start + timedelta(minutes=int(existing.duration_minutes or 0))
        if ex_start < new_end and ex_end > new_start:
            is_candidate_conflict = str(existing.candidate_id) == str(candidate_id)
            conflict_type = "candidate" if is_candidate_conflict else "interviewer"
            msg = (
                "Candidate already has an overlapping scheduled interview."
                if is_candidate_conflict
                else "Interviewer already has an overlapping scheduled interview."
            )
            raise InterviewServiceError(
                msg,
                409,
                "interview_conflict",
                details={
                    "conflict_type": conflict_type,
                    "conflicting_interview_id": str(existing.id),
                    "conflicting_scheduled_at": ex_start.isoformat(),
                    "conflicting_duration_minutes": existing.duration_minutes,
                },
            )


def _base_interview_queryset():
    return (
        Interview.objects.select_related("candidate", "session", "session_round", "interviewer")
        .prefetch_related("feedback_entries")
        .filter(candidate__deleted_at__isnull=True)
    )


def get_interview_by_id(interview_id: Any) -> Interview:
    valid_id = _validate_uuid(interview_id, "interview_id")
    interview = _base_interview_queryset().filter(id=valid_id).first()
    if not interview:
        raise InterviewServiceError("Interview not found.", 404, "interview_not_found")
    return interview


def serialize_interview_feedback(fb: InterviewFeedback) -> dict:
    """Serialize internal-only structured interview feedback."""
    return {
        "id": str(fb.id),
        "interview_id": str(fb.interview_id),
        "author_email": fb.author_email,
        "author_name": fb.author_name,
        "author_role": fb.author_role,
        "score": fb.score,
        "recommendation": fb.recommendation,
        "strengths": fb.strengths,
        "concerns": fb.concerns,
        "notes": fb.notes,
        "is_internal": True,
        "created_at": fb.created_at.isoformat() if fb.created_at else None,
        "updated_at": fb.updated_at.isoformat() if fb.updated_at else None,
    }


def serialize_interview(interview: Interview, include_feedback: bool = True) -> dict:
    """Serialize an Interview along with feedback summary and optional internal feedback entries."""
    entries: List[InterviewFeedback] = list(interview.feedback_entries.all())
    recommendations: Dict[str, int] = {rec: 0 for rec in RECOMMENDATION_ORDER}
    scores: List[float] = []
    for fb in entries:
        if fb.recommendation in recommendations:
            recommendations[fb.recommendation] += 1
        if fb.score is not None and math.isfinite(fb.score):
            scores.append(float(fb.score))

    avg_score = round(sum(scores) / len(scores), 2) if scores else None
    feedback_summary = {
        "count": len(entries),
        "avg_score": avg_score,
        "recommendations": recommendations,
    }

    payload = {
        "id": str(interview.id),
        "candidate_id": str(interview.candidate_id),
        "candidate_name": interview.candidate.name or "" if interview.candidate_id else "",
        "candidate_email": interview.candidate.email or "" if interview.candidate_id else "",
        "session_id": str(interview.session_id),
        "job_title": (interview.session.job_title or interview.session.name or "") if interview.session_id else "",
        "session_round_id": str(interview.session_round_id) if interview.session_round_id else None,
        "round_label": interview.round_label,
        "scheduled_at": interview.scheduled_at.isoformat() if interview.scheduled_at else None,
        "duration_minutes": interview.duration_minutes,
        "timezone_name": interview.timezone_name,
        "mode": interview.mode,
        "meeting_url": _safe_meeting_url_for_output(interview.meeting_url),
        "location": interview.location,
        "instructions": interview.instructions,
        "interviewer_id": str(interview.interviewer_id) if interview.interviewer_id else None,
        "interviewer_email": interview.interviewer_email,
        "interviewer_name": interview.interviewer_name,
        "status": interview.status,
        "cancel_reason": interview.cancel_reason,
        "rescheduled_from_id": str(interview.rescheduled_from_id) if interview.rescheduled_from_id else None,
        "scheduled_by": interview.scheduled_by,
        "version": interview.version,
        "feedback_summary": feedback_summary,
        "created_at": interview.created_at.isoformat() if interview.created_at else None,
        "updated_at": interview.updated_at.isoformat() if interview.updated_at else None,
    }
    if include_feedback:
        payload["feedback_entries"] = [serialize_interview_feedback(fb) for fb in entries]
    return payload


def list_interviews(
    *,
    candidate_id: Optional[str] = None,
    session_id: Optional[str] = None,
    status: Optional[str] = None,
    interviewer_email: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> dict:
    qs = _base_interview_queryset()

    if candidate_id:
        qs = qs.filter(candidate_id=_validate_uuid(candidate_id, "candidate_id"))
    if session_id:
        qs = qs.filter(session_id=_validate_uuid(session_id, "session_id"))
    if status:
        clean_status = str(status).strip().lower()
        if clean_status not in ALL_STATUSES:
            raise InterviewServiceError(
                f"Invalid status filter '{clean_status}'.",
                400,
                "invalid_status",
            )
        qs = qs.filter(status=clean_status)
    if interviewer_email:
        norm_email = _normalize_email(interviewer_email)
        if norm_email:
            qs = qs.filter(interviewer_email__iexact=norm_email)

    page = max(1, int(page))
    page_size = min(100, max(1, int(page_size)))

    qs = qs.order_by("-scheduled_at", "-created_at")
    total = qs.count()
    offset = (page - 1) * page_size
    items = [serialize_interview(item, include_feedback=True) for item in qs[offset : offset + page_size]]

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size if page_size > 0 else 0,
    }


def schedule_interview(
    *,
    candidate_id: Any,
    session_id: Any = None,
    session_round_id: Any = None,
    round_label: str = "Human Interview",
    scheduled_at_raw: Any,
    duration_minutes: Any = 45,
    timezone_name: Any = "Asia/Kolkata",
    mode: Any = "video",
    meeting_url: Any = "",
    location: Any = "",
    instructions: Any = "",
    interviewer_id: Any = None,
    interviewer_email: Any = "",
    interviewer_name: Any = "",
    idempotency_key: Any = None,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Interview, bool]:
    """
    Schedule a human interview for a candidate.
    Returns `(interview, idempotent_replay)`.
    Never mutates candidate pipeline stage.
    """
    valid_cand_id = _validate_uuid(candidate_id, "candidate_id")
    valid_session_id = _validate_uuid(session_id, "session_id") if session_id else None
    valid_round_id = _validate_uuid(session_round_id, "session_round_id") if session_round_id else None
    clean_label = _validate_text(round_label, "round_label", MAX_ROUND_LABEL_LENGTH) or "Human Interview"
    clean_tz = _validate_timezone(timezone_name)
    scheduled_at_utc = _validate_scheduled_at(scheduled_at_raw, clean_tz, must_be_future=True)
    clean_duration = _validate_duration(duration_minutes)
    clean_mode = _validate_mode(mode)
    clean_url = _validate_https_url(meeting_url, allow_empty=True)
    clean_location = _validate_text(location, "location", MAX_LOCATION_LENGTH)
    clean_instructions = _validate_text(instructions, "instructions", MAX_TEXT_LENGTH)
    _validate_mode_requirements(clean_mode, clean_url, clean_location)
    clean_key = _validate_idempotency_key(idempotency_key)
    norm_actor = _normalize_email(actor_email)
    if not norm_actor:
        raise InterviewServiceError("Authenticated actor email is required.", 401, "missing_actor")

    with transaction.atomic():
        candidate = (
            Candidate.objects.select_for_update()
            .filter(id=valid_cand_id, deleted_at__isnull=True)
            .first()
        )
        if not candidate:
            raise InterviewServiceError("Candidate not found.", 404, "candidate_not_found")

        if valid_session_id and str(candidate.session_id) != valid_session_id:
            raise InterviewServiceError(
                "session_id does not match the candidate's session.",
                400,
                "session_mismatch",
            )

        if clean_key:
            existing = _base_interview_queryset().filter(idempotency_key=clean_key).first()
            if existing:
                if str(existing.candidate_id) != str(candidate.id) or existing.rescheduled_from_id is not None:
                    raise InterviewServiceError(
                        "idempotency_key has already been used for a different interview request.",
                        409,
                        "idempotency_conflict",
                    )
                return existing, True

        session_round = None
        if valid_round_id:
            session_round = SessionRound.objects.filter(id=valid_round_id).first()
            if not session_round:
                raise InterviewServiceError("Session round not found.", 404, "session_round_not_found")
            if str(session_round.session_id) != str(candidate.session_id):
                raise InterviewServiceError(
                    "session_round_id does not belong to the candidate's session.",
                    400,
                    "session_round_mismatch",
                )

        interviewer, resolved_email, resolved_name = _resolve_interviewer(
            interviewer_id, interviewer_email, interviewer_name
        )

        _check_interview_conflicts(
            candidate_id=candidate.id,
            interviewer_email=resolved_email,
            new_start=scheduled_at_utc,
            duration_minutes=clean_duration,
        )

        try:
            with transaction.atomic():
                interview = Interview.objects.create(
                    candidate=candidate,
                    session_id=candidate.session_id,
                    session_round=session_round,
                    round_label=clean_label,
                    scheduled_at=scheduled_at_utc,
                    duration_minutes=clean_duration,
                    timezone_name=clean_tz,
                    mode=clean_mode,
                    meeting_url=clean_url,
                    location=clean_location,
                    instructions=clean_instructions,
                    interviewer=interviewer,
                    interviewer_email=resolved_email,
                    interviewer_name=resolved_name,
                    status=InterviewStatus.SCHEDULED.value,
                    scheduled_by=norm_actor,
                    version=1,
                    idempotency_key=clean_key,
                )
        except IntegrityError:
            if clean_key:
                existing = _base_interview_queryset().filter(idempotency_key=clean_key).first()
                if existing:
                    if str(existing.candidate_id) != str(candidate.id) or existing.rescheduled_from_id is not None:
                        raise InterviewServiceError(
                            "idempotency_key has already been used for a different interview request.",
                            409,
                            "idempotency_conflict",
                        )
                    return existing, True
            raise

        _write_audit_log(
            actor_email=norm_actor,
            actor_role=actor_role,
            action="schedule_interview",
            target_id=str(interview.id),
            details={
                "candidate_id": str(candidate.id),
                "session_id": str(candidate.session_id),
                "session_round_id": str(session_round.id) if session_round else None,
                "round_label": clean_label,
                "scheduled_at": scheduled_at_utc.isoformat(),
                "duration_minutes": clean_duration,
                "timezone_name": clean_tz,
                "mode": clean_mode,
                "interviewer_email": resolved_email,
            },
            ip_address=ip_address,
        )

    return get_interview_by_id(interview.id), False


def reschedule_interview(
    interview_id: Any,
    *,
    scheduled_at_raw: Any,
    duration_minutes: Any = None,
    timezone_name: Any = None,
    mode: Any = None,
    meeting_url: Any = None,
    location: Any = None,
    instructions: Any = None,
    reason: Any = "",
    expected_version: Any = None,
    idempotency_key: Any = None,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Interview, bool]:
    """
    Reschedule an active interview while preserving immutable history:
    - Marks the previous interview as `cancelled` with `cancel_reason="Rescheduled: ..."`
      and increments its version.
    - Creates a new linked interview with `status="rescheduled"` and `rescheduled_from=old`.
    Returns `(new_interview, idempotent_replay)`.
    """
    valid_id = _validate_uuid(interview_id, "interview_id")
    clean_key = _validate_idempotency_key(idempotency_key)
    clean_expected_version = _validate_expected_version(expected_version)
    clean_reason = _validate_text(reason, "reason", MAX_REASON_LENGTH)
    norm_actor = _normalize_email(actor_email)
    if not norm_actor:
        raise InterviewServiceError("Authenticated actor email is required.", 401, "missing_actor")

    replayed_interview: Optional[Interview] = None
    created_interview_id: Any = None

    with transaction.atomic():
        if clean_key:
            existing = _base_interview_queryset().filter(idempotency_key=clean_key).first()
            if existing:
                if str(existing.rescheduled_from_id or "") != valid_id:
                    raise InterviewServiceError(
                        "idempotency_key has already been used for a different interview request.",
                        409,
                        "idempotency_conflict",
                    )
                return existing, True

        old_interview = (
            Interview.objects.select_for_update()
            .filter(id=valid_id)
            .first()
        )
        if not old_interview:
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")

        candidate = (
            Candidate.objects.select_for_update()
            .filter(id=old_interview.candidate_id, deleted_at__isnull=True)
            .first()
        )
        if not candidate:
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")

        if clean_expected_version is not None and old_interview.version != clean_expected_version:
            raise InterviewServiceError(
                "Interview has been modified by another user. Please refresh and retry.",
                409,
                "version_conflict",
                details={"current_version": old_interview.version},
            )

        if old_interview.status not in ACTIVE_STATUSES:
            raise InterviewServiceError(
                f"Cannot reschedule an interview with status '{old_interview.status}'.",
                409,
                "invalid_status",
            )

        new_tz = _validate_timezone(timezone_name) if timezone_name is not None else old_interview.timezone_name
        new_scheduled_at = _validate_scheduled_at(scheduled_at_raw, new_tz, must_be_future=True)
        new_duration = _validate_duration(duration_minutes) if duration_minutes is not None else old_interview.duration_minutes
        new_mode = _validate_mode(mode) if mode is not None else old_interview.mode
        new_url = (
            _validate_https_url(meeting_url, allow_empty=True)
            if meeting_url is not None
            else _safe_meeting_url_for_output(old_interview.meeting_url)
        )
        new_location = (
            _validate_text(location, "location", MAX_LOCATION_LENGTH)
            if location is not None
            else old_interview.location
        )
        new_instructions = (
            _validate_text(instructions, "instructions", MAX_TEXT_LENGTH)
            if instructions is not None
            else old_interview.instructions
        )
        _validate_mode_requirements(new_mode, new_url, new_location)

        _check_interview_conflicts(
            candidate_id=candidate.id,
            interviewer_email=old_interview.interviewer_email,
            new_start=new_scheduled_at,
            duration_minutes=new_duration,
            exclude_interview_id=old_interview.id,
        )

        old_version = old_interview.version
        old_scheduled_at = old_interview.scheduled_at.isoformat() if old_interview.scheduled_at else None

        old_interview.status = InterviewStatus.CANCELLED.value
        old_interview.cancel_reason = (
            f"Rescheduled: {clean_reason}" if clean_reason else "Rescheduled"
        )[:MAX_REASON_LENGTH]
        old_interview.version = old_version + 1
        old_interview.save(update_fields=["status", "cancel_reason", "version", "updated_at"])

        try:
            with transaction.atomic():
                new_interview = Interview.objects.create(
                    candidate=candidate,
                    session_id=old_interview.session_id,
                    session_round_id=old_interview.session_round_id,
                    round_label=old_interview.round_label,
                    scheduled_at=new_scheduled_at,
                    duration_minutes=new_duration,
                    timezone_name=new_tz,
                    mode=new_mode,
                    meeting_url=new_url,
                    location=new_location,
                    instructions=new_instructions,
                    interviewer_id=old_interview.interviewer_id,
                    interviewer_email=old_interview.interviewer_email,
                    interviewer_name=old_interview.interviewer_name,
                    status=InterviewStatus.RESCHEDULED.value,
                    rescheduled_from=old_interview,
                    scheduled_by=norm_actor,
                    version=1,
                    idempotency_key=clean_key,
                )
        except IntegrityError:
            if clean_key:
                existing = _base_interview_queryset().filter(idempotency_key=clean_key).first()
                if existing:
                    if str(existing.rescheduled_from_id or "") != valid_id:
                        raise InterviewServiceError(
                            "idempotency_key has already been used for a different interview request.",
                            409,
                            "idempotency_conflict",
                        )
                    transaction.set_rollback(True)
                    replayed_interview = existing
                else:
                    raise
            else:
                raise
        else:
            created_interview_id = new_interview.id
            _write_audit_log(
                actor_email=norm_actor,
                actor_role=actor_role,
                action="reschedule_interview",
                target_id=str(new_interview.id),
                details={
                    "previous_interview_id": str(old_interview.id),
                    "new_interview_id": str(new_interview.id),
                    "candidate_id": str(candidate.id),
                    "old_scheduled_at": old_scheduled_at,
                    "new_scheduled_at": new_scheduled_at.isoformat(),
                    "duration_minutes": new_duration,
                    "timezone_name": new_tz,
                    "mode": new_mode,
                    "reason": clean_reason,
                    "old_version": old_version,
                },
                ip_address=ip_address,
            )

    if replayed_interview is not None:
        return replayed_interview, True
    return get_interview_by_id(created_interview_id), False


def update_interview(
    interview_id: Any,
    *,
    status: Any = None,
    meeting_url: Any = None,
    location: Any = None,
    instructions: Any = None,
    expected_version: Any = None,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Interview:
    """Update interview metadata or transition active status (`completed` | `no_show` | `cancelled`)."""
    valid_id = _validate_uuid(interview_id, "interview_id")
    clean_expected_version = _validate_expected_version(expected_version)
    norm_actor = _normalize_email(actor_email)
    if not norm_actor:
        raise InterviewServiceError("Authenticated actor email is required.", 401, "missing_actor")

    with transaction.atomic():
        interview = Interview.objects.select_for_update().filter(id=valid_id).first()
        if not interview:
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")
        if not Candidate.objects.filter(id=interview.candidate_id, deleted_at__isnull=True).exists():
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")

        if clean_expected_version is not None and interview.version != clean_expected_version:
            raise InterviewServiceError(
                "Interview has been modified by another user. Please refresh and retry.",
                409,
                "version_conflict",
                details={"current_version": interview.version},
            )

        changed_fields: List[str] = []
        audit_changes: Dict[str, Any] = {}

        if status is not None:
            if not isinstance(status, str):
                raise InterviewServiceError("status must be a string.", 400, "invalid_status")
            new_status = status.strip().lower()
            if new_status not in ALL_STATUSES:
                raise InterviewServiceError(f"Invalid interview status '{new_status}'.", 400, "invalid_status")
            if new_status != interview.status:
                allowed = ALLOWED_STATUS_TRANSITIONS.get(interview.status, frozenset())
                if new_status not in allowed:
                    raise InterviewServiceError(
                        f"Cannot transition interview from '{interview.status}' to '{new_status}'.",
                        409,
                        "invalid_status_transition",
                    )
                audit_changes["status"] = {"from": interview.status, "to": new_status}
                interview.status = new_status
                changed_fields.append("status")

        if meeting_url is not None:
            clean_url = _validate_https_url(meeting_url, allow_empty=True)
            if clean_url != interview.meeting_url:
                audit_changes["meeting_url"] = {"updated": True}
                interview.meeting_url = clean_url
                changed_fields.append("meeting_url")

        if location is not None:
            clean_location = _validate_text(location, "location", MAX_LOCATION_LENGTH)
            if interview.mode == InterviewMode.IN_PERSON.value and not clean_location:
                raise InterviewServiceError(
                    "location is required for in_person interviews.",
                    400,
                    "missing_location",
                )
            if clean_location != interview.location:
                audit_changes["location"] = {"updated": True}
                interview.location = clean_location
                changed_fields.append("location")

        if instructions is not None:
            clean_instructions = _validate_text(instructions, "instructions", MAX_TEXT_LENGTH)
            if clean_instructions != interview.instructions:
                audit_changes["instructions"] = {"updated": True}
                interview.instructions = clean_instructions
                changed_fields.append("instructions")

        if changed_fields:
            interview.version += 1
            changed_fields.extend(["version", "updated_at"])
            interview.save(update_fields=changed_fields)
            _write_audit_log(
                actor_email=norm_actor,
                actor_role=actor_role,
                action="update_interview",
                target_id=str(interview.id),
                details={
                    "candidate_id": str(interview.candidate_id),
                    "changes": audit_changes,
                    "new_version": interview.version,
                },
                ip_address=ip_address,
            )

    return get_interview_by_id(valid_id)


def cancel_interview(
    interview_id: Any,
    *,
    reason: Any,
    expected_version: Any = None,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Interview, bool]:
    """
    Cancel an active interview with a required reason (min 5 chars).
    - Raises `409 invalid_status` for `completed` or `no_show` interviews.
    - For already-cancelled interviews: returns `(interview, True)` idempotently when
      reason matches; raises `409 already_cancelled` when attempting to cancel again
      with a different reason (or `409 version_conflict` on stale expected_version).
    Returns `(interview, already_cancelled)`.
    """
    valid_id = _validate_uuid(interview_id, "interview_id")
    clean_expected_version = _validate_expected_version(expected_version)
    clean_reason = _validate_text(reason, "reason", MAX_REASON_LENGTH)
    if len(clean_reason) < MIN_CANCEL_REASON_LENGTH:
        raise InterviewServiceError(
            f"Cancellation reason must be at least {MIN_CANCEL_REASON_LENGTH} characters.",
            400,
            "invalid_reason",
        )
    norm_actor = _normalize_email(actor_email)
    if not norm_actor:
        raise InterviewServiceError("Authenticated actor email is required.", 401, "missing_actor")

    with transaction.atomic():
        interview = Interview.objects.select_for_update().filter(id=valid_id).first()
        if not interview:
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")
        if not Candidate.objects.filter(id=interview.candidate_id, deleted_at__isnull=True).exists():
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")

        if interview.status == InterviewStatus.CANCELLED.value:
            if interview.cancel_reason.strip() == clean_reason:
                return get_interview_by_id(valid_id), True
            if clean_expected_version is not None and interview.version != clean_expected_version:
                raise InterviewServiceError(
                    "Interview has been modified by another user. Please refresh and retry.",
                    409,
                    "version_conflict",
                    details={"current_version": interview.version},
                )
            raise InterviewServiceError("Interview is already cancelled.", 409, "already_cancelled")

        if interview.status in {InterviewStatus.COMPLETED.value, InterviewStatus.NO_SHOW.value}:
            raise InterviewServiceError(
                f"Cannot cancel an interview with status '{interview.status}'.",
                409,
                "invalid_status",
            )

        if clean_expected_version is not None and interview.version != clean_expected_version:
            raise InterviewServiceError(
                "Interview has been modified by another user. Please refresh and retry.",
                409,
                "version_conflict",
                details={"current_version": interview.version},
            )

        old_status = interview.status
        interview.status = InterviewStatus.CANCELLED.value
        interview.cancel_reason = clean_reason
        interview.version += 1
        interview.save(update_fields=["status", "cancel_reason", "version", "updated_at"])

        _write_audit_log(
            actor_email=norm_actor,
            actor_role=actor_role,
            action="cancel_interview",
            target_id=str(interview.id),
            details={
                "candidate_id": str(interview.candidate_id),
                "previous_status": old_status,
                "reason": clean_reason,
                "new_version": interview.version,
            },
            ip_address=ip_address,
        )

    return get_interview_by_id(valid_id), False


def record_interview_feedback(
    interview_id: Any,
    *,
    recommendation: Any,
    score: Any = None,
    strengths: Any = "",
    concerns: Any = "",
    notes: Any = "",
    actor_email: str,
    actor_role: str,
    actor_name: str = "",
    actor_admin_id: Any = None,
    ip_address: str = "",
) -> Tuple[InterviewFeedback, bool]:
    """
    Upsert internal-only structured feedback keyed on `(interview, author_email)`.
    Author identity always comes from authenticated JWT context.
    Never auto-advances, hires, or rejects the candidate.
    Returns `(feedback, created)`.
    """
    valid_id = _validate_uuid(interview_id, "interview_id")
    norm_actor = _normalize_email(actor_email)
    if not norm_actor:
        raise InterviewServiceError("Authenticated actor email is required.", 401, "missing_actor")

    if not isinstance(recommendation, str):
        raise InterviewServiceError("recommendation is required.", 400, "invalid_recommendation")
    clean_rec = recommendation.strip().lower()
    if clean_rec not in VALID_RECOMMENDATIONS:
        raise InterviewServiceError(
            f"Invalid recommendation '{clean_rec}'. Must be one of: {', '.join(RECOMMENDATION_ORDER)}.",
            400,
            "invalid_recommendation",
        )

    clean_score = _validate_score(score)
    clean_strengths = _validate_text(strengths, "strengths", MAX_TEXT_LENGTH)
    clean_concerns = _validate_text(concerns, "concerns", MAX_TEXT_LENGTH)
    clean_notes = _validate_text(notes, "notes", MAX_TEXT_LENGTH)
    if not (clean_strengths or clean_concerns or clean_notes):
        raise InterviewServiceError(
            "Provide at least one of strengths, concerns, or notes.",
            400,
            "missing_feedback_text",
        )

    with transaction.atomic():
        interview = Interview.objects.select_for_update().filter(id=valid_id).first()
        if not interview:
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")
        if not Candidate.objects.filter(id=interview.candidate_id, deleted_at__isnull=True).exists():
            raise InterviewServiceError("Interview not found.", 404, "interview_not_found")
        if interview.status == InterviewStatus.CANCELLED.value:
            raise InterviewServiceError(
                "Cannot record feedback on a cancelled interview.",
                409,
                "invalid_status",
            )

        author = None
        if actor_admin_id:
            valid_admin_id = _validate_uuid(actor_admin_id, "actor_admin_id")
            author = AdminUser.objects.filter(id=valid_admin_id).first()
        if author is None:
            author = AdminUser.objects.filter(email__iexact=norm_actor).first()

        resolved_name = (
            _validate_text(actor_name, "actor_name", MAX_NAME_LENGTH)
            or (author.full_name if author else "")
            or norm_actor
        )

        feedback, created = InterviewFeedback.objects.update_or_create(
            interview=interview,
            author_email=norm_actor,
            defaults={
                "author": author,
                "author_name": resolved_name,
                "author_role": (actor_role or "reviewer")[:50],
                "score": clean_score,
                "recommendation": clean_rec,
                "strengths": clean_strengths,
                "concerns": clean_concerns,
                "notes": clean_notes,
                "is_internal": True,
            },
        )

        _write_audit_log(
            actor_email=norm_actor,
            actor_role=actor_role,
            action="record_interview_feedback",
            target_id=str(interview.id),
            details={
                "feedback_id": str(feedback.id),
                "candidate_id": str(interview.candidate_id),
                "recommendation": clean_rec,
                "score": clean_score,
                "created": created,
                "is_internal": True,
            },
            ip_address=ip_address,
        )

    return feedback, created
