"""
Phase 2 — Unified Candidate Management & 7-Stage Recruitment Pipeline Service
─────────────────────────────────────────────────────────────────────────────
Centralizes:
- Email & phone normalization
- Safe application-level duplicate detection (no name-only matching, no auto-merge)
- 7-stage recruitment pipeline + 4 outcomes with explicit transition rules
- Transactional, version-checked, idempotent stage transitions with immutable
  CandidateStageEvent records (never auto-advanced by AI scores)
- Explicit authorized candidate merge preserving application & assessment history
- Recruiter assignment & append-only internal notes
- N+1-free serialization strictly excluding proctoring coordinates & raw tokens
"""

import os
import re
import uuid
from typing import Dict, List, Optional, Tuple
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from api.models import (
    AdminAuditLog,
    AdminUser,
    ApplicantRoundAttempt,
    Candidate,
    CandidateNote,
    CandidateStage,
    CandidateStageEvent,
    DataDeletionRequest,
    JobApplication,
    JobSeekerAccount,
    ProctoringConsent,
    RecruitmentEmailLog,
    Session,
)

CORE_STAGES: List[str] = [
    CandidateStage.APPLIED.value,
    CandidateStage.APTITUDE.value,
    CandidateStage.CODING.value,
    CandidateStage.AI_INTERVIEW.value,
    CandidateStage.HUMAN_INTERVIEW.value,
    CandidateStage.FINAL_SELECTION.value,
    CandidateStage.OFFER.value,
]

OUTCOME_STAGES: List[str] = [
    CandidateStage.HIRED.value,
    CandidateStage.REJECTED.value,
    CandidateStage.WITHDRAWN.value,
    CandidateStage.ON_HOLD.value,
]

ALL_STAGES: List[str] = CORE_STAGES + OUTCOME_STAGES

FINAL_DECISION_STAGES = frozenset({
    CandidateStage.FINAL_SELECTION.value,
    CandidateStage.OFFER.value,
    CandidateStage.HIRED.value,
    CandidateStage.REJECTED.value,
})

VALID_DECISION_STAGES = frozenset({
    CandidateStage.FINAL_SELECTION.value,
    CandidateStage.OFFER.value,
    CandidateStage.HIRED.value,
    CandidateStage.REJECTED.value,
    CandidateStage.ON_HOLD.value,
})

JOB_APPLICATION_STATUS_FOR_STAGE: Dict[str, str] = {
    CandidateStage.APPLIED.value: "applied",
    CandidateStage.APTITUDE.value: "shortlisted",
    CandidateStage.CODING.value: "shortlisted",
    CandidateStage.AI_INTERVIEW.value: "shortlisted",
    CandidateStage.HUMAN_INTERVIEW.value: "shortlisted",
    CandidateStage.FINAL_SELECTION.value: "shortlisted",
    CandidateStage.OFFER.value: "shortlisted",
    CandidateStage.ON_HOLD.value: "shortlisted",
    CandidateStage.HIRED.value: "hired",
    CandidateStage.REJECTED.value: "rejected",
}

STAGE_LABELS: Dict[str, str] = {choice[0]: choice[1] for choice in CandidateStage.choices}

STAGE_TO_EMAIL_TEMPLATE: Dict[str, str] = {
    CandidateStage.APPLIED.value: "custom",
    CandidateStage.APTITUDE.value: "aptitude",
    CandidateStage.CODING.value: "coding",
    CandidateStage.AI_INTERVIEW.value: "ai_interview",
    CandidateStage.HUMAN_INTERVIEW.value: "human_interview",
    CandidateStage.FINAL_SELECTION.value: "shortlisting",
    CandidateStage.OFFER.value: "offer",
    CandidateStage.HIRED.value: "offer",
    CandidateStage.REJECTED.value: "rejection",
    CandidateStage.WITHDRAWN.value: "custom",
    CandidateStage.ON_HOLD.value: "custom",
}

# Standard allowed transitions. Skipping stages, reopening rejected/withdrawn,
# or leaving 'hired' requires manual_override=True with authorized role & reason.
ALLOWED_TRANSITIONS: Dict[str, set] = {
    CandidateStage.APPLIED.value: {
        CandidateStage.APTITUDE.value,
        CandidateStage.CODING.value,
        CandidateStage.AI_INTERVIEW.value,
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.APTITUDE.value: {
        CandidateStage.CODING.value,
        CandidateStage.AI_INTERVIEW.value,
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.FINAL_SELECTION.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.CODING.value: {
        CandidateStage.AI_INTERVIEW.value,
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.FINAL_SELECTION.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.AI_INTERVIEW.value: {
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.FINAL_SELECTION.value,
        CandidateStage.OFFER.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.HUMAN_INTERVIEW.value: {
        CandidateStage.FINAL_SELECTION.value,
        CandidateStage.OFFER.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.FINAL_SELECTION.value: {
        CandidateStage.OFFER.value,
        CandidateStage.HIRED.value,
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.ON_HOLD.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.OFFER.value: {
        CandidateStage.HIRED.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
        CandidateStage.ON_HOLD.value,
    },
    CandidateStage.ON_HOLD.value: {
        CandidateStage.APPLIED.value,
        CandidateStage.APTITUDE.value,
        CandidateStage.CODING.value,
        CandidateStage.AI_INTERVIEW.value,
        CandidateStage.HUMAN_INTERVIEW.value,
        CandidateStage.FINAL_SELECTION.value,
        CandidateStage.OFFER.value,
        CandidateStage.REJECTED.value,
        CandidateStage.WITHDRAWN.value,
    },
    CandidateStage.REJECTED.value: set(),
    CandidateStage.WITHDRAWN.value: set(),
    CandidateStage.HIRED.value: set(),
}

LEGACY_STATUS_FOR_STAGE: Dict[str, str] = {
    CandidateStage.APPLIED.value: "new",
    CandidateStage.APTITUDE.value: "shortlisted",
    CandidateStage.CODING.value: "shortlisted",
    CandidateStage.AI_INTERVIEW.value: "shortlisted",
    CandidateStage.HUMAN_INTERVIEW.value: "shortlisted",
    CandidateStage.FINAL_SELECTION.value: "shortlisted",
    CandidateStage.OFFER.value: "shortlisted",
    CandidateStage.HIRED.value: "hired",
    CandidateStage.REJECTED.value: "rejected",
    CandidateStage.WITHDRAWN.value: "withdrawn",
    CandidateStage.ON_HOLD.value: "on_hold",
}

MANAGE_ROLES = frozenset({"super_admin", "admin", "hiring_manager"})
SUPER_ROLES = frozenset({"super_admin", "admin"})
ELIGIBLE_ASSIGNEE_ROLES = frozenset({"super_admin", "admin", "hiring_manager", "reviewer"})
VALID_NOTE_TYPES = frozenset({"internal", "human_interview", "accommodation", "merge"})
MAX_REASON_LENGTH = 1000
MAX_NOTES_LENGTH = 5000
MAX_NAME_LENGTH = 255


def validate_uuid(raw_value: Optional[str], field_name: str = "id") -> str:
    text = str(raw_value or "").strip()
    try:
        return str(uuid.UUID(text))
    except (ValueError, TypeError, AttributeError):
        raise PipelineError(f"Invalid UUID for {field_name}.", 400, "invalid_uuid")


def _resolve_assignable_recruiter(
    recruiter_email: str,
    recruiter_id: Optional[str],
    actor_email: str = "",
    actor_role: str = "",
) -> Tuple[Optional[AdminUser], str]:
    """
    Strictly validate recruiter assignment:
    - Reject inactive AdminUser accounts (by ID or email).
    - Reject ineligible roles (e.g. support_admin).
    - Reject arbitrary unverified emails (allow only active eligible AdminUser or
      env-configured bootstrap admin email / authorized caller).
    """
    norm_email = normalize_email(recruiter_email)
    clean_id = str(recruiter_id or "").strip() or None

    if clean_id:
        valid_id = validate_uuid(clean_id, "assigned_recruiter_id")
        admin_user = AdminUser.objects.filter(id=valid_id).first()
        if not admin_user:
            raise PipelineError("Assigned AdminUser not found.", 404, "recruiter_not_found")
        if not admin_user.is_active:
            raise PipelineError("Cannot assign an inactive admin user.", 400, "recruiter_inactive")
        if admin_user.role not in ELIGIBLE_ASSIGNEE_ROLES:
            raise PipelineError(
                f"Role '{admin_user.role}' is not eligible for candidate assignment.",
                400,
                "recruiter_role_not_eligible",
            )
        return admin_user, normalize_email(admin_user.email)

    if not norm_email:
        return None, ""

    try:
        validate_email(norm_email)
    except DjangoValidationError:
        raise PipelineError("Invalid recruiter email address.", 400, "invalid_recruiter_email")

    admin_user = AdminUser.objects.filter(email__iexact=norm_email).first()
    if admin_user:
        if not admin_user.is_active:
            raise PipelineError("Cannot assign an inactive admin user.", 400, "recruiter_inactive")
        if admin_user.role not in ELIGIBLE_ASSIGNEE_ROLES:
            raise PipelineError(
                f"Role '{admin_user.role}' is not eligible for candidate assignment.",
                400,
                "recruiter_role_not_eligible",
            )
        return admin_user, normalize_email(admin_user.email)

    from api.apps import normalize_admin_email
    bootstrap_admin = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
    if (
        bootstrap_admin
        and norm_email == bootstrap_admin
        and actor_role in SUPER_ROLES
    ):
        return None, norm_email

    raise PipelineError(
        "Recruiter email does not match an active eligible admin user.",
        400,
        "recruiter_not_found",
    )


class PipelineError(Exception):
    """Structured error carrying HTTP status code and machine-readable code."""

    def __init__(self, message: str, status_code: int = 400, code: str = "pipeline_error", data: dict = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.data = data or {}


def normalize_email(raw_email: Optional[str]) -> str:
    if not raw_email:
        return ""
    return str(raw_email).strip().lower()


def normalize_phone(raw_phone: Optional[str]) -> str:
    if not raw_phone:
        return ""
    return re.sub(r"\D+", "", str(raw_phone))


def _phones_soft_match(norm_a: str, norm_b: str) -> bool:
    if not norm_a or not norm_b:
        return False
    if len(norm_a) < 7 or len(norm_b) < 7:
        return False
    if norm_a == norm_b:
        return True
    if len(norm_a) >= 10 and len(norm_b) >= 10 and norm_a[-10:] == norm_b[-10:]:
        return True
    return False


def _effective_normalized_email(candidate: Candidate) -> str:
    return candidate.normalized_email or normalize_email(candidate.email)


def _effective_normalized_phone(candidate: Candidate) -> str:
    return candidate.normalized_phone or normalize_phone(candidate.phone)


def _effective_applied_at(candidate: Candidate):
    if candidate.applied_at:
        return candidate.applied_at
    try:
        apps = list(candidate.seeker_application.all())
        if apps and apps[0].applied_at:
            return apps[0].applied_at
    except Exception:
        pass
    return candidate.created_at


def _brief_candidate(c: Candidate) -> dict:
    return {
        "id": str(c.id),
        "name": c.name or "Unnamed Candidate",
        "email": c.email or "",
        "normalized_email": _effective_normalized_email(c),
        "phone": c.phone or "",
        "session_id": str(c.session_id),
        "session_name": c.session.name if getattr(c, "session_id", None) and c.session else "",
        "job_title": c.session.job_title if getattr(c, "session_id", None) and c.session else "",
        "pipeline_stage": c.pipeline_stage,
        "pipeline_stage_label": STAGE_LABELS.get(c.pipeline_stage, c.pipeline_stage),
        "applied_at": c.applied_at.isoformat() if c.applied_at else (c.created_at.isoformat() if c.created_at else None),
    }


def find_duplicates(
    session_id: Optional[str],
    email: str = "",
    phone: str = "",
    exclude_candidate_id: Optional[str] = None,
) -> Dict[str, object]:
    """
    Safe application-level duplicate detection.
    - Exact normalized email in the SAME session => duplicate match (blocks create).
    - Exact normalized email in OTHER sessions => informational cross-session match.
    - Matching normalized phone (>=7 digits, or matching last 10 digits) => soft warning ONLY.
    - Never matches by name alone and never auto-merges.
    """
    norm_email = normalize_email(email)
    norm_phone = normalize_phone(phone)

    exact_email_matches: List[dict] = []
    cross_session_email_matches: List[dict] = []
    phone_soft_matches: List[dict] = []

    base_qs = Candidate.objects.select_related("session").filter(deleted_at__isnull=True)
    if session_id:
        session_id = validate_uuid(session_id, "session_id")
    if exclude_candidate_id:
        exclude_candidate_id = validate_uuid(exclude_candidate_id, "exclude_candidate_id")
        base_qs = base_qs.exclude(id=exclude_candidate_id)

    if norm_email:
        email_qs = base_qs.filter(
            Q(normalized_email=norm_email) | Q(email__iexact=norm_email)
        )
        for cand in email_qs[:25]:
            item = _brief_candidate(cand)
            if session_id and str(cand.session_id) == str(session_id):
                exact_email_matches.append(item)
            else:
                cross_session_email_matches.append(item)

    if norm_phone and len(norm_phone) >= 7:
        phone_scope = base_qs
        if session_id:
            phone_scope = phone_scope.filter(session_id=session_id)
        exact_ids = {m["id"] for m in exact_email_matches}
        tail = norm_phone[-10:] if len(norm_phone) >= 10 else norm_phone
        phone_candidates = phone_scope.filter(
            Q(normalized_phone=norm_phone)
            | Q(normalized_phone__endswith=tail)
            | Q(phone__icontains=tail[-4:])
        )[:50]
        for cand in phone_candidates:
            if str(cand.id) in exact_ids:
                continue
            if _phones_soft_match(norm_phone, _effective_normalized_phone(cand)):
                phone_soft_matches.append(_brief_candidate(cand))

    return {
        "normalized_email": norm_email,
        "normalized_phone": norm_phone,
        "has_same_session_email_duplicate": len(exact_email_matches) > 0,
        "exact_email_matches": exact_email_matches,
        "cross_session_email_matches": cross_session_email_matches,
        "phone_soft_matches": phone_soft_matches,
    }


def _safe_resume_reference(candidate: Candidate) -> Optional[dict]:
    """Expose a safe resume reference without leaking host absolute filesystem paths."""
    raw = candidate.resume_file_path
    if not raw:
        return None
    if raw.startswith("http://") or raw.startswith("https://"):
        return {"filename": os.path.basename(raw) or "resume", "url": raw, "available": True}
    filename = os.path.basename(raw.replace("\\", "/")) or "resume"
    signed_url = None
    try:
        from api.services.private_documents import build_signed_document_url, resolve_contained_path
        upload_root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "uploads")
        resolved = resolve_contained_path(upload_root, raw)
        if resolved is None:
            resolved = raw if os.path.isabs(raw) and os.path.isfile(raw) else None
        if resolved is not None and os.path.isfile(resolved):
            signed_url = build_signed_document_url("candidate_resume", str(candidate.id))
    except Exception:
        signed_url = None
    return {"filename": filename, "url": signed_url, "available": bool(signed_url)}


def _summarize_assessments(attempts: List[ApplicantRoundAttempt]) -> dict:
    from api.services.assessment_invitation_service import get_invitation_status
    from api.services.assessment_result_release_service import (
        _is_coding_verified,
        compute_release_state,
        get_release_meta,
        is_attempt_released_to_candidate,
    )

    groups = {
        "aptitude": [],
        "coding": [],
        "ai_interview": [],
        "human_interview": [],
    }
    type_map = {
        "mcq": "aptitude",
        "coding": "coding",
        "interview": "ai_interview",
        "human_interview": "human_interview",
    }
    # Intentionally excludes ProctoringRecording coordinates & raw access_token / token_hash.
    now = timezone.now()
    for att in sorted(attempts, key=lambda a: (a.round.round_number if a.round else 99, str(a.id))):
        rt = att.round.round_type if att.round else ""
        bucket = type_map.get(rt, "aptitude")
        score = None
        if rt == "mcq":
            score = att.mcq_score if att.mcq_score is not None else att.overall_score
        elif rt == "coding":
            score = att.coding_score if att.coding_score is not None else att.overall_score
        elif rt == "interview":
            score = att.interview_score if att.interview_score is not None else att.overall_score
        elif rt == "human_interview":
            score = att.human_interview_score if att.human_interview_score is not None else att.overall_score

        invitation_status = get_invitation_status(att, now=now)
        release_meta = get_release_meta(att)
        release_state = compute_release_state(att)
        result_released = is_attempt_released_to_candidate(att)
        released_at = release_meta.get("approved_at") if result_released else None

        coding_verified = bool(_is_coding_verified(att)) if rt == "coding" else None

        groups[bucket].append({
            "attempt_id": str(att.id),
            "round_id": str(att.round_id),
            "round_number": att.round.round_number if att.round else None,
            "round_name": att.round.name if att.round else "",
            "round_type": rt,
            "status": att.status,
            "invitation_status": invitation_status,
            "result_released": result_released,
            "release_state": release_state,
            "released_at": released_at,
            "coding_verified": coding_verified,
            "token_prefix": att.token_prefix or "",
            "token_expires_at": att.token_expires_at.isoformat() if att.token_expires_at else None,
            "started_at": att.started_at.isoformat() if att.started_at else None,
            "submitted_at": att.submitted_at.isoformat() if att.submitted_at else None,
            "score": score,
            "overall_score": att.overall_score,
            "passing_score": att.round.passing_score if att.round else None,
            "interview_summary": att.interview_summary or "",
            "interview_recommendation": att.interview_recommendation or "",
            "interview_transcript_count": len(att.interview_transcript or []),
            "interview_transcript": (att.interview_transcript or [])[:20] if rt == "interview" else [],
            "human_interview_score": att.human_interview_score,
            "human_interview_notes": att.human_interview_notes or "",
            "human_interview_scheduled_at": (
                att.human_interview_scheduled_at.isoformat() if att.human_interview_scheduled_at else None
            ),
            "human_interview_meeting_url": att.human_interview_meeting_url or "",
        })
    return groups


def base_candidate_queryset():
    return Candidate.objects.select_related(
        "session",
        "session__company",
        "seeker",
        "assigned_recruiter",
    ).filter(deleted_at__isnull=True)


def serialize_candidate_card(c: Candidate) -> dict:
    applied_at = _effective_applied_at(c)
    attempts = list(c.round_attempts.all()) if hasattr(c, "_prefetched_objects_cache") and "round_attempts" in c._prefetched_objects_cache else []
    completed_rounds = sum(1 for a in attempts if a.status in ("completed", "submitted", "evaluated"))
    return {
        "id": str(c.id),
        "name": c.name or "Unnamed Candidate",
        "email": c.email or "",
        "normalized_email": _effective_normalized_email(c),
        "phone": c.phone or "",
        "normalized_phone": _effective_normalized_phone(c),
        "location": c.location or "",
        "session_id": str(c.session_id),
        "session_name": c.session.name if c.session else "",
        "job_title": c.session.job_title if c.session else "",
        "company_name": c.session.company.name if c.session and c.session.company else "",
        "pipeline_stage": c.pipeline_stage,
        "pipeline_stage_label": STAGE_LABELS.get(c.pipeline_stage, c.pipeline_stage),
        "legacy_status": c.status,
        "source": c.source or "upload",
        "is_registered_seeker": c.seeker_id is not None,
        "seeker_id": str(c.seeker_id) if c.seeker_id else None,
        "assigned_recruiter_email": c.assigned_recruiter_email or (
            c.assigned_recruiter.email if c.assigned_recruiter_id and c.assigned_recruiter else ""
        ),
        "assigned_recruiter_name": (
            c.assigned_recruiter.full_name if c.assigned_recruiter_id and c.assigned_recruiter else ""
        ),
        "match_score": c.match_score,
        "total_experience_years": c.total_experience_years,
        "version": c.version,
        "completed_rounds_count": completed_rounds,
        "total_attempts_count": len(attempts),
        "applied_at": applied_at.isoformat() if applied_at else None,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def serialize_stage_event(evt: CandidateStageEvent) -> dict:
    return {
        "id": str(evt.id),
        "from_stage": evt.from_stage,
        "from_stage_label": STAGE_LABELS.get(evt.from_stage, evt.from_stage) if evt.from_stage else "",
        "to_stage": evt.to_stage,
        "to_stage_label": STAGE_LABELS.get(evt.to_stage, evt.to_stage),
        "changed_by": evt.changed_by,
        "actor_type": evt.actor_type,
        "reason": evt.reason,
        "notes": evt.notes,
        "metadata": evt.metadata or {},
        "created_at": evt.created_at.isoformat() if evt.created_at else None,
    }


def serialize_candidate_note(note: CandidateNote) -> dict:
    return {
        "id": str(note.id),
        "note_type": note.note_type,
        "body": note.body,
        "author_email": note.author_email,
        "author_role": note.author_role,
        "is_internal": note.is_internal,
        "created_at": note.created_at.isoformat() if note.created_at else None,
    }


def serialize_candidate_detail(c: Candidate, include_internal_notes: bool = True) -> dict:
    card = serialize_candidate_card(c)
    attempts = list(c.round_attempts.select_related("round").all()) if not (
        hasattr(c, "_prefetched_objects_cache") and "round_attempts" in c._prefetched_objects_cache
    ) else list(c.round_attempts.all())
    events = list(c.stage_events.all()[:100])
    notes = list(c.pipeline_notes.all()[:100]) if include_internal_notes else []

    apps = list(c.seeker_application.all())
    app_info = None
    if apps:
        app = apps[0]
        app_info = {
            "id": str(app.id),
            "status": app.status,
            "cover_note": app.cover_note or "",
            "applied_at": app.applied_at.isoformat() if app.applied_at else None,
            "has_offer_letter": bool(app.offer_letter_path),
        }

    # Include candidate email history (tokens are redacted by Phase 1 email service)
    norm_email = _effective_normalized_email(c)
    email_q = Q(candidate_id=c.id)
    if norm_email:
        email_q |= Q(recipient_email__iexact=norm_email)
    email_logs = RecruitmentEmailLog.objects.filter(email_q).order_by("-created_at")[:50]
    email_history = [
        {
            "id": str(log.id),
            "recipient_email": log.recipient_email,
            "template_type": log.template_type,
            "template_slug": log.template_slug,
            "subject": log.subject,
            "status": log.status,
            "provider": log.provider,
            "is_test_send": log.is_test_send,
            "sent_by": log.sent_by,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in email_logs
    ]

    dupes = find_duplicates(
        session_id=str(c.session_id),
        email=c.email or "",
        phone=c.phone or "",
        exclude_candidate_id=str(c.id),
    )

    decisions = [
        serialize_stage_event(e)
        for e in events
        if (isinstance(e.metadata, dict) and e.metadata.get("is_final_decision") is True)
        or e.to_stage in FINAL_DECISION_STAGES
    ]

    interviews_data = []
    try:
        from api.models import Interview
        interviews_qs = (
            Interview.objects.filter(candidate=c)
            .select_related("session_round", "interviewer")
            .prefetch_related("feedback_entries")
            .order_by("-scheduled_at")[:50]
        )
        for intv in interviews_qs:
            feedback_list = (
                [
                    {
                        "id": str(fb.id),
                        "author_email": fb.author_email,
                        "author_name": fb.author_name or fb.author_email,
                        "author_role": fb.author_role,
                        "score": fb.score,
                        "recommendation": fb.recommendation,
                        "strengths": fb.strengths or "",
                        "concerns": fb.concerns or "",
                        "notes": fb.notes or "",
                        "is_internal": bool(fb.is_internal),
                        "created_at": fb.created_at.isoformat() if fb.created_at else None,
                        "updated_at": fb.updated_at.isoformat() if fb.updated_at else None,
                    }
                    for fb in intv.feedback_entries.all()
                ]
                if include_internal_notes
                else []
            )
            interviews_data.append({
                "id": str(intv.id),
                "candidate_id": str(intv.candidate_id),
                "session_id": str(intv.session_id),
                "session_round_id": str(intv.session_round_id) if intv.session_round_id else None,
                "round_label": intv.round_label,
                "scheduled_at": intv.scheduled_at.isoformat() if intv.scheduled_at else None,
                "duration_minutes": intv.duration_minutes,
                "timezone_name": intv.timezone_name,
                "mode": intv.mode,
                "meeting_url": (
                    intv.meeting_url
                    if intv.meeting_url and str(intv.meeting_url).startswith("https://")
                    else ""
                ),
                "location": intv.location or "",
                "instructions": intv.instructions or "",
                "interviewer_id": str(intv.interviewer_id) if intv.interviewer_id else None,
                "interviewer_email": intv.interviewer_email or "",
                "interviewer_name": intv.interviewer_name or "",
                "status": intv.status,
                "cancel_reason": intv.cancel_reason or "",
                "rescheduled_from_id": str(intv.rescheduled_from_id) if intv.rescheduled_from_id else None,
                "scheduled_by": intv.scheduled_by or "",
                "version": intv.version,
                "feedback_entries": feedback_list,
                "created_at": intv.created_at.isoformat() if intv.created_at else None,
                "updated_at": intv.updated_at.isoformat() if intv.updated_at else None,
            })
    except Exception:
        interviews_data = []

    card.update({
        "session_work_location": c.session.work_location if c.session else "",
        "session_stipend_display": c.session.stipend_display if c.session else "",
        "resume_reference": _safe_resume_reference(c),
        "application": app_info,
        "accommodations": c.accommodations or {},
        "recommendation": c.recommendation or "",
        "match_details": c.match_details if isinstance(c.match_details, dict) else {},
        "normalized_skills": c.normalized_skills or [],
        "recommended_email_template": STAGE_TO_EMAIL_TEMPLATE.get(c.pipeline_stage, "custom"),
        "allowed_next_stages": sorted(ALLOWED_TRANSITIONS.get(c.pipeline_stage, set())),
        "stage_history": [serialize_stage_event(e) for e in events],
        "decisions": decisions,
        "interviews": interviews_data,
        "assessments": _summarize_assessments(attempts),
        "email_history": email_history,
        "notes": [serialize_candidate_note(n) for n in notes] if include_internal_notes else [],
        "duplicate_warnings": {
            "exact_email_matches": dupes["exact_email_matches"],
            "cross_session_email_matches": dupes["cross_session_email_matches"],
            "phone_soft_matches": dupes["phone_soft_matches"],
        },
        # Explicitly exclude proctoring coordinates & raw tokens.
        "proctoring_coordinates_exposed": False,
    })
    return card


def _write_audit(actor_email: str, actor_role: str, action: str, target_id: str, details: dict, ip_address: str = ""):
    try:
        AdminAuditLog.objects.create(
            admin_email=actor_email or "admin@between.com",
            admin_role=actor_role or "super_admin",
            action=action,
            target_type="candidate",
            target_id=str(target_id),
            details=details or {},
            ip_address=(ip_address or "")[:45],
        )
    except Exception:
        pass


def create_pipeline_candidate(
    data: dict,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Candidate, dict]:
    """Create a candidate linked to a recruitment session with safe duplicate checks."""
    session_id = str(data.get("session_id") or "").strip()
    name = str(data.get("name") or "").strip()
    raw_email = str(data.get("email") or "").strip()
    raw_phone = str(data.get("phone") or "").strip()
    location = str(data.get("location") or "").strip()
    source = str(data.get("source") or "admin_manual").strip()[:50]
    initial_stage = str(data.get("pipeline_stage") or CandidateStage.APPLIED.value).strip().lower()
    accommodations = data.get("accommodations") if isinstance(data.get("accommodations"), dict) else {}
    initial_note = str(data.get("initial_note") or "").strip()

    if not session_id:
        raise PipelineError("session_id is required.", 400, "missing_session_id")
    session_id = validate_uuid(session_id, "session_id")
    if not name:
        raise PipelineError("Candidate full name is required.", 400, "missing_name")
    if len(name) > MAX_NAME_LENGTH:
        raise PipelineError(f"Candidate name cannot exceed {MAX_NAME_LENGTH} characters.", 400, "name_too_long")

    norm_email = normalize_email(raw_email)
    if not norm_email:
        raise PipelineError("Candidate email is required.", 400, "missing_email")
    try:
        validate_email(norm_email)
    except DjangoValidationError:
        raise PipelineError("Invalid candidate email address.", 400, "invalid_email")

    if initial_stage not in ALL_STAGES:
        raise PipelineError(f"Invalid pipeline_stage '{initial_stage}'.", 400, "invalid_stage")

    if len(initial_note) > MAX_NOTES_LENGTH:
        raise PipelineError(f"Initial note cannot exceed {MAX_NOTES_LENGTH} characters.", 400, "note_too_long")

    # Strip any client-supplied location waiver authorization metadata.
    clean_accommodations = {
        k: v
        for k, v in accommodations.items()
        if k not in ("waive_location_authorized_by", "waive_location_authorized_role")
    }
    if clean_accommodations.get("waive_location") is True:
        clean_accommodations["waive_location_authorized_by"] = actor_email
        clean_accommodations["waive_location_authorized_role"] = (
            "super_admin" if actor_role in SUPER_ROLES else actor_role
        )

    assigned_user, assigned_email = _resolve_assignable_recruiter(
        recruiter_email=data.get("assigned_recruiter_email") or "",
        recruiter_id=data.get("assigned_recruiter_id"),
        actor_email=actor_email,
        actor_role=actor_role,
    )

    norm_phone = normalize_phone(raw_phone)
    now = timezone.now()
    try:
        with transaction.atomic():
            # Lock the parent Session row inside the transaction to serialize concurrent
            # candidate creation within the same session (no DB unique constraint added yet).
            session = Session.objects.select_for_update().filter(id=session_id).first()
            if not session:
                raise PipelineError("Recruitment session not found.", 404, "session_not_found")

            dupes = find_duplicates(session_id=str(session.id), email=norm_email, phone=raw_phone)
            if dupes["has_same_session_email_duplicate"]:
                raise PipelineError(
                    "A candidate with this email already exists in this recruitment session.",
                    409,
                    "duplicate_candidate_email",
                    {"duplicate_matches": dupes["exact_email_matches"]},
                )

            seeker = JobSeekerAccount.objects.filter(email__iexact=norm_email).first()
            if seeker and source == "admin_manual":
                source = "registered_seeker"

            candidate = Candidate.objects.create(
                session=session,
                name=name[:MAX_NAME_LENGTH],
                email=norm_email,
                normalized_email=norm_email,
                phone=raw_phone[:50] if raw_phone else None,
                normalized_phone=norm_phone[:32] if norm_phone else None,
                seeker=seeker,
                location=location[:255] if location else None,
                pipeline_stage=initial_stage,
                status=LEGACY_STATUS_FOR_STAGE.get(initial_stage, "new"),
                source=source,
                accommodations=clean_accommodations,
                assigned_recruiter=assigned_user,
                assigned_recruiter_email=assigned_email,
                applied_at=now,
                version=1,
                created_at=now,
            )
            CandidateStageEvent.objects.create(
                candidate=candidate,
                from_stage="",
                to_stage=initial_stage,
                changed_by=actor_email,
                actor_type="admin",
                reason="Candidate added to recruitment pipeline",
                notes=initial_note[:MAX_NOTES_LENGTH] if initial_note else "",
                metadata={"source": source, "linked_seeker": seeker is not None},
                created_at=now,
            )
            if initial_note:
                CandidateNote.objects.create(
                    candidate=candidate,
                    note_type="internal",
                    body=initial_note,
                    author_email=actor_email,
                    author_role=actor_role,
                    is_internal=True,
                    created_at=now,
                )
    except IntegrityError:
        raise PipelineError(
            "Candidate could not be created due to a concurrent duplicate conflict. Please retry.",
            409,
            "duplicate_conflict",
        )

    _write_audit(
        actor_email,
        actor_role,
        "create_candidate",
        str(candidate.id),
        {
            "session_id": str(session.id),
            "pipeline_stage": initial_stage,
            "source": source,
            "phone_soft_warning_count": len(dupes["phone_soft_matches"]),
        },
        ip_address,
    )
    return candidate, {
        "phone_soft_matches": dupes["phone_soft_matches"],
        "cross_session_email_matches": dupes["cross_session_email_matches"],
    }


def update_pipeline_candidate(
    candidate_id: str,
    data: dict,
    actor_email: str,
    actor_role: str,
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> Tuple[Candidate, dict]:
    """Update allowed profile fields (stage changes MUST go through transition_candidate_stage)."""
    if "pipeline_stage" in data or "status" in data:
        raise PipelineError(
            "Stage changes must use the centralized /transition endpoint.",
            400,
            "use_transition_endpoint",
        )

    candidate_id = validate_uuid(candidate_id, "candidate_id")
    if session_id:
        session_id = validate_uuid(session_id, "session_id")

    with transaction.atomic():
        qs = Candidate.objects.select_for_update().filter(id=candidate_id, deleted_at__isnull=True)
        if session_id:
            qs = qs.filter(session_id=session_id)
        candidate = qs.first()
        if not candidate:
            raise PipelineError("Candidate not found.", 404, "candidate_not_found")

        updated_fields = []
        warnings = {"phone_soft_matches": [], "cross_session_email_matches": []}

        if "name" in data:
            new_name = str(data.get("name") or "").strip()
            if not new_name:
                raise PipelineError("Candidate name cannot be empty.", 400, "invalid_name")
            if len(new_name) > MAX_NAME_LENGTH:
                raise PipelineError(f"Candidate name cannot exceed {MAX_NAME_LENGTH} characters.", 400, "name_too_long")
            candidate.name = new_name[:MAX_NAME_LENGTH]
            updated_fields.append("name")

        if "email" in data:
            norm_email = normalize_email(data.get("email"))
            if not norm_email:
                raise PipelineError("Candidate email cannot be empty.", 400, "invalid_email")
            try:
                validate_email(norm_email)
            except DjangoValidationError:
                raise PipelineError("Invalid email address.", 400, "invalid_email")
            dupes = find_duplicates(
                session_id=str(candidate.session_id),
                email=norm_email,
                exclude_candidate_id=str(candidate.id),
            )
            if dupes["has_same_session_email_duplicate"]:
                raise PipelineError(
                    "Another candidate in this session already uses that email.",
                    409,
                    "duplicate_candidate_email",
                    {"duplicate_matches": dupes["exact_email_matches"]},
                )
            warnings["cross_session_email_matches"] = dupes["cross_session_email_matches"]
            candidate.email = norm_email
            candidate.normalized_email = norm_email
            updated_fields.extend(["email", "normalized_email"])

        if "phone" in data:
            raw_phone = str(data.get("phone") or "").strip()
            norm_phone = normalize_phone(raw_phone)
            if norm_phone:
                dupes = find_duplicates(
                    session_id=str(candidate.session_id),
                    phone=raw_phone,
                    exclude_candidate_id=str(candidate.id),
                )
                warnings["phone_soft_matches"] = dupes["phone_soft_matches"]
            candidate.phone = raw_phone[:50] if raw_phone else None
            candidate.normalized_phone = norm_phone[:32] if norm_phone else None
            updated_fields.extend(["phone", "normalized_phone"])

        if "location" in data:
            candidate.location = str(data.get("location") or "").strip()[:255] or None
            updated_fields.append("location")

        if "accommodations" in data:
            acc = data.get("accommodations")
            if not isinstance(acc, dict):
                raise PipelineError("accommodations must be a JSON object.", 400, "invalid_accommodations")
            # Never trust client-supplied waive_location_authorized_* fields.
            merged_acc = dict(candidate.accommodations or {})
            had_waiver = bool(merged_acc.get("waive_location") is True)
            for k, v in acc.items():
                if k in ("waive_location_authorized_by", "waive_location_authorized_role"):
                    continue
                merged_acc[k] = v
            if merged_acc.get("waive_location") is True:
                if not had_waiver:
                    merged_acc["waive_location_authorized_by"] = actor_email
                    merged_acc["waive_location_authorized_role"] = (
                        "super_admin" if actor_role in SUPER_ROLES else actor_role
                    )
            else:
                merged_acc.pop("waive_location_authorized_by", None)
                merged_acc.pop("waive_location_authorized_role", None)
            candidate.accommodations = merged_acc
            updated_fields.append("accommodations")

        if updated_fields:
            candidate.version = (candidate.version or 1) + 1
            updated_fields.extend(["version", "updated_at"])
            candidate.save(update_fields=list(dict.fromkeys(updated_fields)))

    _write_audit(
        actor_email,
        actor_role,
        "update_candidate",
        str(candidate.id),
        {"session_id": str(candidate.session_id), "updated_fields": sorted(set(updated_fields))},
        ip_address,
    )
    return candidate, warnings


def transition_candidate_stage(
    candidate_id: str,
    to_stage: str,
    actor_email: str,
    actor_role: str,
    reason: str = "",
    notes: str = "",
    manual_override: bool = False,
    expected_version: Optional[int] = None,
    idempotency_key: Optional[str] = None,
    session_id: Optional[str] = None,
    ip_address: str = "",
    metadata: Optional[dict] = None,
) -> Tuple[Candidate, CandidateStageEvent, bool]:
    """
    Centralized, transactional, concurrency-safe stage transition.
    Returns (candidate, stage_event, idempotent_replay).
    Never advances candidates automatically based on AI scores.
    """
    if actor_role not in MANAGE_ROLES:
        raise PipelineError("Insufficient permissions to change candidate stage.", 403, "forbidden")

    candidate_id = validate_uuid(candidate_id, "candidate_id")
    if session_id:
        session_id = validate_uuid(session_id, "session_id")

    target_stage = str(to_stage or "").strip().lower()
    if target_stage not in ALL_STAGES:
        raise PipelineError(f"Invalid target stage '{target_stage}'.", 400, "invalid_stage")

    clean_reason = str(reason or "").strip()
    clean_notes = str(notes or "").strip()
    if len(clean_reason) > MAX_REASON_LENGTH:
        raise PipelineError(f"Reason cannot exceed {MAX_REASON_LENGTH} characters.", 400, "reason_too_long")
    if len(clean_notes) > MAX_NOTES_LENGTH:
        raise PipelineError(f"Notes cannot exceed {MAX_NOTES_LENGTH} characters.", 400, "notes_too_long")
    clean_idem = str(idempotency_key or "").strip()[:128] or None

    def _replay_existing(key: str):
        existing = CandidateStageEvent.objects.select_related("candidate").filter(idempotency_key=key).first()
        if not existing:
            return None
        if str(existing.candidate_id) != str(candidate_id):
            raise PipelineError(
                "Idempotency key has already been used for a different candidate.",
                409,
                "idempotency_conflict",
            )
        if session_id and str(existing.candidate.session_id) != str(session_id):
            raise PipelineError("Candidate not found in specified session.", 404, "candidate_not_found")
        return existing.candidate, existing, True

    denied_override_audit = None
    try:
        with transaction.atomic():
            if clean_idem:
                replayed = _replay_existing(clean_idem)
                if replayed is not None:
                    return replayed

            qs = Candidate.objects.select_for_update().filter(id=candidate_id, deleted_at__isnull=True)
            if session_id:
                qs = qs.filter(session_id=session_id)
            candidate = qs.first()
            if not candidate:
                raise PipelineError("Candidate not found.", 404, "candidate_not_found")

            # Re-check idempotency AFTER acquiring row lock so concurrent retries with the
            # same key & expected_version replay cleanly instead of failing with version_conflict.
            if clean_idem:
                replayed = _replay_existing(clean_idem)
                if replayed is not None:
                    return replayed

            if expected_version is not None:
                try:
                    expected_int = int(expected_version)
                except (TypeError, ValueError):
                    raise PipelineError("expected_version must be an integer.", 400, "invalid_version")
                if (candidate.version or 1) != expected_int:
                    raise PipelineError(
                        "Candidate was modified concurrently. Refresh and retry the stage change.",
                        409,
                        "version_conflict",
                        {"current_version": candidate.version, "current_stage": candidate.pipeline_stage},
                    )

            from_stage = candidate.pipeline_stage or CandidateStage.APPLIED.value
            if from_stage == target_stage:
                raise PipelineError(
                    f"Candidate is already in stage '{STAGE_LABELS.get(target_stage, target_stage)}'.",
                    400,
                    "no_op_transition",
                )

            allowed_next = ALLOWED_TRANSITIONS.get(from_stage, set())
            is_standard = target_stage in allowed_next

            if not is_standard:
                if not manual_override:
                    raise PipelineError(
                        f"Transition from '{STAGE_LABELS.get(from_stage, from_stage)}' to "
                        f"'{STAGE_LABELS.get(target_stage, target_stage)}' requires manual_override=true with a reason.",
                        400,
                        "invalid_transition",
                        {
                            "from_stage": from_stage,
                            "to_stage": target_stage,
                            "allowed_next_stages": sorted(allowed_next),
                        },
                    )
                if from_stage == CandidateStage.HIRED.value and actor_role not in SUPER_ROLES:
                    denied_override_audit = (
                        str(candidate.id),
                        {"session_id": str(candidate.session_id), "from_stage": from_stage, "to_stage": target_stage},
                    )
                    raise PipelineError(
                        "Only super_admin can move a candidate out of the 'hired' stage.",
                        403,
                        "hired_override_forbidden",
                    )
                if len(clean_reason) < 5:
                    raise PipelineError(
                        "A reason of at least 5 characters is required for manual stage overrides.",
                        400,
                        "override_reason_required",
                    )

            prev_version = candidate.version or 1
            new_version = prev_version + 1
            candidate.pipeline_stage = target_stage
            candidate.status = LEGACY_STATUS_FOR_STAGE.get(target_stage, candidate.status)
            candidate.version = new_version
            candidate.save(update_fields=["pipeline_stage", "status", "version", "updated_at"])

            target_app_status = JOB_APPLICATION_STATUS_FOR_STAGE.get(target_stage)
            if target_app_status:
                for app in JobApplication.objects.select_for_update().filter(candidate=candidate):
                    # Never silently overwrite withdrawn applications (or hired without override).
                    if app.status == "withdrawn":
                        continue
                    if app.status == "hired" and target_app_status != "hired" and not manual_override:
                        continue
                    if app.status != target_app_status:
                        app.status = target_app_status
                        app.save(update_fields=["status", "updated_at"])

            event_metadata = {}
            if isinstance(metadata, dict):
                event_metadata.update(metadata)
            event_metadata.update({
                "manual_override": bool(manual_override and not is_standard),
                "previous_version": prev_version,
                "new_version": new_version,
                "session_id": str(candidate.session_id),
            })

            event = CandidateStageEvent.objects.create(
                candidate=candidate,
                from_stage=from_stage,
                to_stage=target_stage,
                changed_by=actor_email,
                actor_type="admin",
                reason=clean_reason or f"Moved to {STAGE_LABELS.get(target_stage, target_stage)}",
                notes=clean_notes,
                idempotency_key=clean_idem,
                metadata=event_metadata,
            )
    except IntegrityError:
        if clean_idem:
            replayed = _replay_existing(clean_idem)
            if replayed is not None:
                return replayed
        raise PipelineError("Concurrent stage transition conflict. Please retry.", 409, "concurrency_conflict")
    except PipelineError:
        if denied_override_audit is not None:
            # Write outside atomic() so the denied attempt audit entry is NOT rolled back.
            _write_audit(
                actor_email,
                actor_role,
                "candidate_stage_override_denied",
                denied_override_audit[0],
                denied_override_audit[1],
                ip_address,
            )
        raise

    _write_audit(
        actor_email,
        actor_role,
        "candidate_stage_transition",
        str(candidate.id),
        {
            "session_id": str(candidate.session_id),
            "from_stage": event.from_stage,
            "to_stage": event.to_stage,
            "manual_override": bool(event.metadata.get("manual_override")),
            "version": candidate.version,
        },
        ip_address,
    )
    return candidate, event, False


def record_hiring_decision(
    candidate_id: str,
    *,
    decision_stage: str,
    reason: str,
    notes: str = "",
    expected_version: Optional[int] = None,
    idempotency_key: Optional[str] = None,
    manual_override: bool = False,
    offer_details: Optional[dict] = None,
    session_id: Optional[str] = None,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Candidate, CandidateStageEvent, bool]:
    """
    Record an explicit final hiring decision by delegating strictly to
    transition_candidate_stage (preserves locking, idempotency, immutable events,
    audit log, and super_admin RBAC for leaving 'hired').
    """
    stage = str(decision_stage or "").strip().lower()
    if stage not in VALID_DECISION_STAGES:
        allowed = ", ".join(sorted(VALID_DECISION_STAGES))
        raise PipelineError(
            f"Invalid decision_stage '{stage}'. Must be one of: {allowed}.",
            400,
            "invalid_decision_stage",
        )

    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 5:
        raise PipelineError(
            "A clear decision reason (at least 5 characters) is required.",
            400,
            "decision_reason_required",
        )

    if offer_details is not None and not isinstance(offer_details, dict):
        raise PipelineError("offer_details must be a JSON object.", 400, "invalid_offer_details")

    decision_meta: dict = {"is_final_decision": True}
    if offer_details:
        decision_meta["offer_details"] = offer_details

    return transition_candidate_stage(
        candidate_id=candidate_id,
        to_stage=stage,
        actor_email=actor_email,
        actor_role=actor_role,
        reason=clean_reason,
        notes=notes,
        manual_override=manual_override,
        expected_version=expected_version,
        idempotency_key=idempotency_key,
        session_id=session_id,
        ip_address=ip_address,
        metadata=decision_meta,
    )


def assign_candidate_recruiter(
    candidate_id: str,
    actor_email: str,
    actor_role: str,
    recruiter_email: str = "",
    recruiter_id: Optional[str] = None,
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> Candidate:
    if actor_role not in MANAGE_ROLES:
        raise PipelineError("Insufficient permissions to assign recruiters.", 403, "forbidden")

    candidate_id = validate_uuid(candidate_id, "candidate_id")
    if session_id:
        session_id = validate_uuid(session_id, "session_id")

    admin_user, norm_email = _resolve_assignable_recruiter(
        recruiter_email=recruiter_email,
        recruiter_id=recruiter_id,
        actor_email=actor_email,
        actor_role=actor_role,
    )

    with transaction.atomic():
        qs = Candidate.objects.select_for_update().filter(id=candidate_id, deleted_at__isnull=True)
        if session_id:
            qs = qs.filter(session_id=session_id)
        candidate = qs.first()
        if not candidate:
            raise PipelineError("Candidate not found.", 404, "candidate_not_found")

        previous = candidate.assigned_recruiter_email
        candidate.assigned_recruiter = admin_user
        candidate.assigned_recruiter_email = norm_email
        candidate.version = (candidate.version or 1) + 1
        candidate.save(update_fields=["assigned_recruiter", "assigned_recruiter_email", "version", "updated_at"])

    _write_audit(
        actor_email,
        actor_role,
        "assign_candidate_recruiter",
        str(candidate.id),
        {
            "session_id": str(candidate.session_id),
            "previous_recruiter": previous,
            "assigned_recruiter": norm_email,
        },
        ip_address,
    )
    return candidate


def add_candidate_note(
    candidate_id: str,
    body: str,
    note_type: str,
    actor_email: str,
    actor_role: str,
    session_id: Optional[str] = None,
    ip_address: str = "",
) -> CandidateNote:
    clean_body = str(body or "").strip()
    clean_type = str(note_type or "internal").strip().lower()
    if not clean_body:
        raise PipelineError("Note body cannot be empty.", 400, "empty_note")
    if len(clean_body) > MAX_NOTES_LENGTH:
        raise PipelineError(f"Note body cannot exceed {MAX_NOTES_LENGTH} characters.", 400, "note_too_long")
    if clean_type not in VALID_NOTE_TYPES:
        raise PipelineError(f"Invalid note_type '{clean_type}'.", 400, "invalid_note_type")

    candidate_id = validate_uuid(candidate_id, "candidate_id")
    if session_id:
        session_id = validate_uuid(session_id, "session_id")

    qs = Candidate.objects.filter(id=candidate_id, deleted_at__isnull=True)
    if session_id:
        qs = qs.filter(session_id=session_id)
    candidate = qs.first()
    if not candidate:
        raise PipelineError("Candidate not found.", 404, "candidate_not_found")

    note = CandidateNote.objects.create(
        candidate=candidate,
        note_type=clean_type,
        body=clean_body,
        author_email=actor_email,
        author_role=actor_role,
        is_internal=True,
    )
    _write_audit(
        actor_email,
        actor_role,
        "add_candidate_note",
        str(candidate.id),
        {"session_id": str(candidate.session_id), "note_id": str(note.id), "note_type": clean_type},
        ip_address,
    )
    return note


def merge_candidates(
    source_candidate_id: str,
    target_candidate_id: str,
    session_id: str,
    reason: str,
    actor_email: str,
    actor_role: str,
    ip_address: str = "",
) -> Tuple[Candidate, dict]:
    """
    Explicit, authorized, same-session merge preserving application & assessment history.
    Never called automatically and never matches by name alone.
    """
    if actor_role not in MANAGE_ROLES:
        raise PipelineError("Insufficient permissions to merge candidates.", 403, "forbidden")
    source_candidate_id = validate_uuid(source_candidate_id, "source_candidate_id")
    target_candidate_id = validate_uuid(target_candidate_id, "target_candidate_id")
    if not session_id:
        raise PipelineError("session_id is required to merge candidates.", 400, "missing_session_id")
    session_id = validate_uuid(session_id, "session_id")
    if source_candidate_id == target_candidate_id:
        raise PipelineError("Two distinct candidate IDs are required.", 400, "invalid_merge_ids")
    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 5:
        raise PipelineError("A merge reason (at least 5 characters) is required.", 400, "merge_reason_required")
    if len(clean_reason) > MAX_REASON_LENGTH:
        raise PipelineError(f"Merge reason cannot exceed {MAX_REASON_LENGTH} characters.", 400, "reason_too_long")

    with transaction.atomic():
        # Deterministic UUID ordering prevents deadlocks when two merges reference the same pair.
        locked = {
            str(c.id): c
            for c in Candidate.objects.select_for_update()
            .filter(id__in=[source_candidate_id, target_candidate_id])
            .order_by("id")
        }
        source = locked.get(source_candidate_id)
        target = locked.get(target_candidate_id)
        if not source or not target:
            raise PipelineError("Source or target candidate not found.", 404, "candidate_not_found")
        if source.deleted_at is not None:
            if source.status == "merged":
                raise PipelineError(
                    "Source candidate has already been merged.",
                    409,
                    "already_merged",
                )
            raise PipelineError("Source candidate is archived or deleted.", 404, "candidate_not_found")
        if target.deleted_at is not None:
            raise PipelineError("Target candidate is archived or deleted.", 409, "target_archived")
        if str(source.session_id) != str(target.session_id) or str(source.session_id) != session_id:
            raise PipelineError("Candidates must belong to the same recruitment session to merge.", 400, "cross_session_merge_forbidden")

        # Prevent silent loss of colliding round attempts on the same round
        source_round_ids = set(ApplicantRoundAttempt.objects.filter(candidate=source).values_list("round_id", flat=True))
        target_round_ids = set(ApplicantRoundAttempt.objects.filter(candidate=target).values_list("round_id", flat=True))
        if source_round_ids & target_round_ids:
            raise PipelineError(
                "Both candidates already have attempts on the same round; resolve manually before merging.",
                409,
                "attempt_collision",
            )

        moved_attempts = ApplicantRoundAttempt.objects.filter(candidate=source).update(candidate=target)
        # Use narrowly scoped manager helper (bulk .update() is blocked everywhere else).
        moved_events = CandidateStageEvent.objects.reparent_for_merge(source, target)
        moved_notes = CandidateNote.objects.filter(candidate=source).update(candidate=target)
        moved_emails = RecruitmentEmailLog.objects.filter(candidate=source).update(candidate=target)
        moved_consents = ProctoringConsent.objects.filter(candidate=source).update(candidate=target)
        moved_dsars = DataDeletionRequest.objects.filter(candidate=source).update(candidate=target)
        moved_apps = JobApplication.objects.filter(candidate=source).update(candidate=target)
        from api.models import Interview
        moved_interviews = Interview.objects.filter(candidate=source).update(
            candidate=target, session=target.session
        )

        source_had_accommodations = bool(source.accommodations)

        # Preserve missing contact/profile references on target without overwriting populated target values
        target_fields = []
        if not target.phone and source.phone:
            target.phone = source.phone
            target.normalized_phone = _effective_normalized_phone(source)
            target_fields.extend(["phone", "normalized_phone"])
        if not target.seeker_id and source.seeker_id:
            target.seeker_id = source.seeker_id
            target_fields.append("seeker")
        if not target.resume_file_path and source.resume_file_path:
            target.resume_file_path = source.resume_file_path
            target_fields.append("resume_file_path")
        if not target.location and source.location:
            target.location = source.location
            target_fields.append("location")
        target.version = (target.version or 1) + 1
        target_fields.extend(["version", "updated_at"])
        target.save(update_fields=list(dict.fromkeys(target_fields)))

        now = timezone.now()
        source.deleted_at = now
        source.status = "merged"
        source.version = (source.version or 1) + 1
        source.save(update_fields=["deleted_at", "status", "version", "updated_at"])

        CandidateNote.objects.create(
            candidate=target,
            note_type="merge",
            body=(
                f"Merged candidate {source.id} into {target.id}. "
                f"Reason: {clean_reason}"
                + (" (Source had accommodation settings — review manually; waivers are not auto-transferred.)" if source_had_accommodations else "")
            ),
            author_email=actor_email,
            author_role=actor_role,
            is_internal=True,
            created_at=now,
        )

    summary = {
        "source_candidate_id": str(source.id),
        "target_candidate_id": str(target.id),
        "moved_attempts": moved_attempts,
        "moved_stage_events": moved_events,
        "moved_notes": moved_notes,
        "moved_email_logs": moved_emails,
        "moved_consents": moved_consents,
        "moved_deletion_requests": moved_dsars,
        "moved_applications": moved_apps,
        "moved_interviews": moved_interviews,
        "source_had_accommodations": source_had_accommodations,
    }
    _write_audit(
        actor_email,
        actor_role,
        "merge_candidates",
        str(target.id),
        {**summary, "session_id": str(target.session_id), "reason": clean_reason},
        ip_address,
    )
    return target, summary
