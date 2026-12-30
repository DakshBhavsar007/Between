"""
Phase 3C.1 — Candidate Experience Status Mapping & Safe Serialization Service
──────────────────────────────────────────────────────────────────────────────
Migration-free single source of truth for candidate-facing application state:
- Derives the 14-state priority candidate status from existing models
  (`JobApplication`, `Candidate`, `ApplicantRoundAttempt`).
- Serializes candidate applications strictly through Phase 3B's
  `assessment_result_release_service` boundary and Phase 3A's invitation
  status helper.
- Never exposes `min_match_score`, `is_below_min_score`, internal `match_score`,
  `passing_score`, raw tokens, `token_hash`, `token_prefix`, GPS coordinates,
  `CandidateNote`, or internal AI interview summaries / recommendations /
  hiring likelihood / transcripts.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
import os
from typing import Dict, Iterable, List, Optional, Tuple
import uuid

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware, make_aware
from jose import ExpiredSignatureError, JWTError, jwt

from api.models import (
    ApplicantRoundAttempt,
    CandidateStageEvent,
    JobApplication,
    RecruitmentEmailLog,
    SessionRound,
)
from api.services.assessment_invitation_service import (
    SUBMITTED_STATUSES,
    get_invitation_status,
)
from api.services.assessment_result_release_service import (
    _is_coding_verified,
    compute_release_state,
    get_candidate_released_payload,
    get_release_meta,
    is_attempt_released_to_candidate,
)

CANDIDATE_STATUS_LABELS: Dict[str, str] = {
    "withdrawn": "Withdrawn",
    "offer": "Offer",
    "rejected": "Rejected",
    "on_hold": "On Hold",
    "final_decision": "Final Decision",
    "interview_stage": "Interview Stage",
    "assessment_in_progress": "Assessment In Progress",
    "assessment_invited": "Assessment Invited",
    "result_released": "Result Released",
    "pending_recruiter_review": "Pending Recruiter Review",
    "pending_evaluation": "Pending Evaluation",
    "assessment_submitted": "Assessment Submitted",
    "under_initial_review": "Under Initial Review",
    "application_submitted": "Application Submitted",
}

_EPOCH_UTC = datetime.min.replace(tzinfo=dt_timezone.utc)
_TERMINAL_OR_PAUSED_KEYS = frozenset({"withdrawn", "offer", "rejected", "on_hold"})
PORTAL_LAUNCH_TOKEN_TYPE = "portal_assessment_launch"
PORTAL_LAUNCH_TOKEN_TTL_MINUTES = 15

_PUBLIC_STAGE_LABELS: Dict[str, str] = {
    "applied": "Application received",
    "aptitude": "Aptitude assessment stage",
    "coding": "Coding assessment stage",
    "ai_interview": "AI interview stage",
    "human_interview": "Interview stage",
    "final_selection": "Under final review",
    "offer": "Offer stage",
    "hired": "Offer extended",
    "on_hold": "Application on hold",
    "withdrawn": "Application withdrawn",
}

_PUBLIC_EMAIL_TEMPLATE_TITLES: Dict[str, str] = {
    "aptitude": "Aptitude assessment update sent",
    "coding": "Coding assessment update sent",
    "ai_interview": "AI interview update sent",
    "human_interview": "Interview update sent",
    "shortlisting": "Application update email sent",
    "offer": "Offer email sent",
    "rejection": "Application decision email sent",
}

_TIMELINE_EVENT_PRIORITY: Dict[str, int] = {
    "result_released": 60,
    "email_sent": 50,
    "assessment_submitted": 40,
    "assessment_started": 30,
    "assessment_invited": 20,
    "stage_updated": 15,
    "application_submitted": 10,
}


def _status(key: str) -> Dict[str, str]:
    return {"key": key, "label": CANDIDATE_STATUS_LABELS[key]}


def _ensure_aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if is_aware(dt):
        return dt
    return make_aware(dt)


def _attempt_sort_key(att) -> Tuple[int, datetime, str]:
    round_num = 0
    if getattr(att, "round_id", None) and getattr(att, "round", None):
        round_num = int(getattr(att.round, "round_number", 0) or 0)
    ts = _ensure_aware(getattr(att, "submitted_at", None)) or _ensure_aware(getattr(att, "started_at", None)) or _EPOCH_UTC
    return (round_num, ts, str(getattr(att, "id", "")))


def _get_submitted_attempts(attempts: List) -> List:
    submitted = [
        att for att in attempts
        if getattr(att, "status", None) in SUBMITTED_STATUSES
        or getattr(att, "locked_at", None) is not None
    ]
    submitted.sort(key=_attempt_sort_key)
    return submitted


def _find_active_attempts(attempts: List, now: datetime) -> Tuple[List, List]:
    """Return `(in_progress_attempts, invited_attempts)` sorted by round_number ascending."""
    in_progress = []
    invited = []
    for att in attempts:
        inv_status = get_invitation_status(att, now=now)
        if inv_status == "in_progress":
            in_progress.append(att)
        elif inv_status == "invited" and getattr(att, "status", None) == "pending":
            invited.append(att)

    def _round_order(att):
        r_num = getattr(att.round, "round_number", 999) if getattr(att, "round", None) else 999
        return (int(r_num), str(getattr(att, "id", "")))

    in_progress.sort(key=_round_order)
    invited.sort(key=_round_order)
    return in_progress, invited


def _is_under_initial_review(app, candidate) -> bool:
    if candidate is not None:
        if (getattr(candidate, "assigned_recruiter_email", "") or "").strip():
            return True
        if getattr(candidate, "assigned_recruiter_id", None) is not None:
            return True
        cand_applied = _ensure_aware(getattr(candidate, "applied_at", None))
        cand_updated = _ensure_aware(getattr(candidate, "updated_at", None))
        if cand_applied and cand_updated and cand_updated > cand_applied + timedelta(seconds=1):
            return True
    app_applied = _ensure_aware(getattr(app, "applied_at", None))
    app_updated = _ensure_aware(getattr(app, "updated_at", None))
    if app_applied and app_updated and app_updated > app_applied + timedelta(seconds=1):
        return True
    return False


def derive_candidate_status(app, candidate, attempts: Optional[Iterable] = None, now: Optional[datetime] = None) -> Dict[str, str]:
    """
    Centralized 14-state priority model (migration-free, single source of truth).
    Returns `{"key": <state_key>, "label": <display_label>}`.
    """
    check_time = now or timezone.now()
    attempts_list = list(attempts) if attempts is not None else []
    stage = (getattr(candidate, "pipeline_stage", "") or "").strip().lower() if candidate is not None else ""
    app_status = (getattr(app, "status", "") or "").strip().lower() if app is not None else ""

    submitted_attempts = _get_submitted_attempts(attempts_list)
    latest_submitted = submitted_attempts[-1] if submitted_attempts else None
    in_progress_attempts, invited_attempts = _find_active_attempts(attempts_list, check_time)

    # 1. withdrawn
    if stage == "withdrawn":
        return _status("withdrawn")

    # 2. offer
    if stage in ("offer", "hired") or app_status == "hired":
        return _status("offer")

    # 3. rejected — only expose when explicitly reflected on app.status OR latest relevant attempt is released.
    if app_status == "rejected":
        return _status("rejected")
    if stage == "rejected":
        if latest_submitted is not None and is_attempt_released_to_candidate(latest_submitted):
            return _status("rejected")
        # Hide unfinalized rejection behind pending_recruiter_review / under_initial_review.
        if latest_submitted is not None:
            return _status("pending_recruiter_review")
        return _status("under_initial_review")

    # 4. on_hold
    if stage == "on_hold":
        return _status("on_hold")

    # 5. final_decision
    if stage == "final_selection":
        return _status("final_decision")

    # 7 & 8 take precedence over 6 (interview_stage) when an active attempt supersedes it.
    # 7. assessment_in_progress
    if in_progress_attempts:
        return _status("assessment_in_progress")

    # 8. assessment_invited
    if invited_attempts:
        return _status("assessment_invited")

    # 6. interview_stage (when no active invited/in-progress attempt supersedes it)
    if stage in ("ai_interview", "human_interview"):
        return _status("interview_stage")

    # 9. result_released
    if latest_submitted is not None and is_attempt_released_to_candidate(latest_submitted):
        return _status("result_released")

    # 10. pending_recruiter_review
    if latest_submitted is not None and getattr(latest_submitted, "status", None) == "evaluated":
        return _status("pending_recruiter_review")

    # 11. pending_evaluation (includes unverified coding attempts)
    if (
        latest_submitted is not None
        and getattr(latest_submitted, "status", None) in ("submitted", "completed")
        and compute_release_state(latest_submitted) == "pending_evaluation"
    ):
        return _status("pending_evaluation")

    # 12. assessment_submitted (fallback for submitted/completed/locked attempts)
    if latest_submitted is not None:
        return _status("assessment_submitted")

    # 13. under_initial_review
    if (stage in ("", "applied")) and _is_under_initial_review(app, candidate):
        return _status("under_initial_review")

    # 14. application_submitted
    return _status("application_submitted")


def _is_date_passed(r_cfg: dict, now: datetime) -> bool:
    if not isinstance(r_cfg, dict):
        return False
    raw_dt = r_cfg.get("result_announcement_date")
    if not raw_dt:
        return False
    try:
        parsed = parse_datetime(str(raw_dt))
        if parsed is None:
            return False
        parsed = _ensure_aware(parsed)
        return now >= parsed
    except Exception:
        return False


def _safe_offer_letter_url(offer_letter_path: Optional[str], app_id=None) -> Optional[str]:
    if not offer_letter_path or not app_id:
        return None
    try:
        from api.services.private_documents import (
            OFFER_LETTER_EXTENSIONS,
            build_signed_document_url,
            resolve_contained_path,
        )
        upload_root = os.getenv("UPLOAD_DIR", "uploads")
        if not resolve_contained_path(offer_letter_path, upload_root, OFFER_LETTER_EXTENSIONS):
            return None
        return build_signed_document_url("offer_letter", app_id)
    except Exception:
        return None


def serialize_candidate_application(
    app,
    session,
    candidate,
    attempts: Optional[Iterable],
    sorted_rounds: List[dict],
    now: Optional[datetime] = None,
    session_rounds_by_number: Optional[Dict[int, SessionRound]] = None,
) -> dict:
    """
    Serialize a single candidate-facing JobApplication safely and deterministically.
    Preserves backward-compatible keys expected by existing Phase 3A/3A.2/3B tests,
    adds Phase 3C 14-state status & launchability fields, and strictly omits
    internal scores, thresholds, AI summaries, notes, raw tokens, and GPS data.
    """
    check_time = now or timezone.now()
    attempts_list = list(attempts) if attempts is not None else []
    clean_rounds = [r for r in (sorted_rounds or []) if isinstance(r, dict)]
    clean_rounds.sort(key=lambda r: int(r.get("order", 1)))

    if session_rounds_by_number is None:
        sr_map: Dict[int, SessionRound] = {
            sr.round_number: sr
            for sr in SessionRound.objects.filter(session=session)
        }
    else:
        sr_map = session_rounds_by_number

    attempts_by_round_id = {str(att.round_id): att for att in attempts_list if getattr(att, "round_id", None)}
    attempts_by_round_number = {}
    for att in attempts_list:
        if getattr(att, "round", None) and getattr(att.round, "round_number", None) is not None:
            attempts_by_round_number[int(att.round.round_number)] = att

    derived = derive_candidate_status(app, candidate, attempts_list, now=check_time)
    status_key = derived["key"]
    status_label = derived["label"]

    # Legacy `status` & `visible_round_index` calculation (without leaking unfinalized rejections).
    max_declared_order = 0
    for r in clean_rounds:
        if _is_date_passed(r, check_time):
            max_declared_order = max(max_declared_order, int(r.get("order", 1)))

    cand_round = candidate.current_round_index if candidate else 1
    cand_status = candidate.status if candidate else "new"
    final_round_order = int(clean_rounds[-1].get("order", 1)) if clean_rounds else 1

    visible_round_index = 1
    seeker_status = "applied"

    if status_key == "rejected":
        seeker_status = "rejected"
        visible_round_index = cand_round
    elif app.status == "hired":
        seeker_status = "hired"
        visible_round_index = final_round_order
    elif cand_status == "hired":
        if final_round_order <= max_declared_order:
            seeker_status = "hired"
            visible_round_index = final_round_order
        else:
            visible_round_index = final_round_order
            seeker_status = "shortlisted" if visible_round_index > 1 else "applied"
    else:
        # Never leak an unfinalized rejection via legacy `status`.
        highest_cleared_declared = min(max(cand_round - 1, 0), max_declared_order)
        if cand_round > len(clean_rounds):
            visible_round_index = cand_round
        else:
            visible_round_index = min(highest_cleared_declared + 1, len(clean_rounds) if clean_rounds else 1)
        seeker_status = "shortlisted" if visible_round_index > 1 else "applied"

    # Format rounds strictly via get_candidate_released_payload().
    ui_rounds = []
    for r in clean_rounds:
        r_order = int(r.get("order", 1))
        sr_obj = sr_map.get(r_order)
        att = (
            attempts_by_round_id.get(str(sr_obj.id))
            if sr_obj is not None
            else attempts_by_round_number.get(r_order)
        )

        r_score = None
        r_feedback = None
        r_released_at = None
        r_released = False
        r_release_state = "not_started"
        r_status = None
        r_invitation_status = "not_invited"
        r_coding_verified = None

        if att is not None:
            r_status = att.status
            r_invitation_status = get_invitation_status(att, now=check_time)
            raw_rel_state = compute_release_state(att)
            # Keep Phase 3B neutral candidate-safe state label (`pending_review` / `released`).
            r_release_state = "released" if raw_rel_state in ("released", "release_failed") else (
                "pending_review" if att.status in SUBMITTED_STATUSES else att.status
            )
            released_payload = get_candidate_released_payload(att)
            r_released = released_payload["result_released"]
            r_score = released_payload["score"]
            r_feedback = released_payload["feedback"]
            r_released_at = released_payload["released_at"]

            r_type = sr_obj.round_type if sr_obj is not None else (r.get("round_type") or r.get("type"))
            if r_released and r_type == "coding":
                r_coding_verified = bool(_is_coding_verified(att))

        ui_rounds.append({
            "round_id": str(sr_obj.id) if sr_obj is not None else None,
            "name": r.get("name"),
            "interviewer": r.get("interviewer"),
            "order": r.get("order"),
            "result_announcement_date": r.get("result_announcement_date"),
            "score": r_score,
            "feedback": r_feedback,
            "released_at": r_released_at,
            "result_released": r_released,
            "release_state": r_release_state,
            "attempt_status": r_status,
            "invitation_status": r_invitation_status,
            "coding_verified": r_coding_verified,
            "passing_score": None,
        })

    # Launchability metadata — never exposes raw tokens or token_hash.
    can_launch_round = False
    launchable_round_id = None
    launchable_round_name = None
    if candidate is not None and status_key not in _TERMINAL_OR_PAUSED_KEYS:
        in_progress_attempts, invited_attempts = _find_active_attempts(attempts_list, check_time)
        launch_att = in_progress_attempts[0] if in_progress_attempts else (
            invited_attempts[0] if invited_attempts else None
        )
        if launch_att is not None:
            can_launch_round = True
            launchable_round_id = str(launch_att.round_id)
            launchable_round_name = launch_att.round.name if getattr(launch_att, "round", None) else None

    # Never leak unreleased scores, AI summaries, or recommendations via rejection_reason.
    rejection_reason = None
    if seeker_status == "rejected":
        if candidate is not None:
            rel_attempt = None
            failed_sr = sr_map.get(candidate.current_round_index)
            if failed_sr is not None:
                rel_attempt = attempts_by_round_id.get(str(failed_sr.id))
            if rel_attempt is None:
                submitted = _get_submitted_attempts(attempts_list)
                rel_attempt = submitted[-1] if submitted else None
            if rel_attempt is not None and is_attempt_released_to_candidate(rel_attempt):
                rel = get_candidate_released_payload(rel_attempt)
                if rel["feedback"]:
                    rejection_reason = rel["feedback"]
                elif rel["score"] is not None:
                    rejection_reason = f"Released score: {rel['score']}%"
        if not rejection_reason:
            rejection_reason = "Application was not shortlisted for the next stage."

    return {
        "id": str(app.id),
        "job_id": str(session.id),
        "job_title": session.job_title,
        "company_name": session.company.name if session.company else "Between Partner",
        "company_logo_path": None,
        "status": seeker_status,
        "candidate_status": status_key,
        "candidate_status_label": status_label,
        "accepted_terms": app.accepted_terms,
        "offer_letter_url": _safe_offer_letter_url(app.offer_letter_path, app_id=app.id),
        "cover_note": app.cover_note,
        "applied_at": app.applied_at.isoformat() if app.applied_at else None,
        "updated_at": app.updated_at.isoformat() if app.updated_at else None,
        "rounds": ui_rounds,
        "visible_round_index": visible_round_index,
        "agent_processing_status": "success",
        "can_launch_round": can_launch_round,
        "launchable_round_id": launchable_round_id,
        "launchable_round_name": launchable_round_name,
        "test_link": None,
        "test_round_name": launchable_round_name,
        "rejection_reason": rejection_reason,
        "candidate_id": str(candidate.id) if candidate else None,
    }


def _get_jwt_signing_config() -> Tuple[str, str]:
    """Load JWT signing config from api.decorators with no fallback secret."""
    from api.decorators import JWT_ALGORITHM, JWT_SECRET

    if not JWT_SECRET or not JWT_SECRET.strip():
        raise RuntimeError("JWT_SECRET is required for portal assessment launch tokens.")
    return JWT_SECRET, JWT_ALGORITHM


def mint_portal_launch_token(attempt: ApplicantRoundAttempt, seeker) -> Tuple[str, str]:
    """
    Mint a short-lived (15 min) portal-scoped assessment launch JWT without
    exposing stored raw tokens or mutating `attempt.token_hash` / `attempt.access_token`.
    Returns `(launch_jwt, expires_at_iso)`.
    """
    if str(attempt.candidate.session_id) != str(attempt.round.session_id):
        raise ValueError("Attempt candidate and round must belong to the same session.")

    owns_application = JobApplication.objects.filter(
        seeker_id=seeker.id,
        session_id=attempt.round.session_id,
        candidate_id=attempt.candidate_id,
        seeker__is_active=True,
        seeker__is_banned=False,
    ).exists()
    if not owns_application:
        raise ValueError("Seeker does not have an active application matching this attempt.")

    secret, algorithm = _get_jwt_signing_config()
    now = timezone.now()
    expires_at = now + timedelta(minutes=PORTAL_LAUNCH_TOKEN_TTL_MINUTES)
    payload = {
        "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
        "attempt_id": str(attempt.id),
        "seeker_id": str(seeker.id),
        "session_id": str(attempt.round.session_id),
        "round_id": str(attempt.round_id),
        "exp": int(expires_at.timestamp()),
    }
    launch_jwt = jwt.encode(payload, secret, algorithm=algorithm)
    return launch_jwt, expires_at.isoformat()


def resolve_attempt_from_portal_launch_token(
    raw_token: Optional[str],
    now: Optional[datetime] = None,
) -> Tuple[Optional[ApplicantRoundAttempt], Optional[Tuple[int, str, str]]]:
    """
    Validate a short-lived portal assessment launch JWT and resolve its
    `ApplicantRoundAttempt`. Returns `(attempt, err)` matching
    `resolve_attempt_by_token`'s `(status_code, code, message)` error tuple.

    Enforces signature/expiry, `token_type`, UUID validity, same-session/same-round
    binding, active seeker JobApplication ownership, non-revocation, and invitation
    expiration. Attempt lock / idempotent replay checks remain handled by submission
    endpoints.
    """
    if not raw_token or not isinstance(raw_token, str):
        return None, (401, "missing_token", "Missing test access token")
    cleaned = raw_token.strip()
    if not cleaned:
        return None, (401, "missing_token", "Missing test access token")

    secret, algorithm = _get_jwt_signing_config()
    try:
        payload = jwt.decode(
            cleaned,
            secret,
            algorithms=[algorithm],
            options={"require_exp": True},
        )
    except ExpiredSignatureError:
        return None, (401, "token_expired", "Assessment launch token has expired")
    except JWTError:
        return None, (401, "invalid_token", "Invalid access token")

    if not isinstance(payload, dict) or payload.get("token_type") != PORTAL_LAUNCH_TOKEN_TYPE:
        return None, (401, "invalid_token", "Invalid access token")

    exp_claim = payload.get("exp")
    if isinstance(exp_claim, bool) or not isinstance(exp_claim, (int, float)):
        return None, (401, "invalid_token", "Invalid access token")

    try:
        attempt_uuid = uuid.UUID(str(payload.get("attempt_id", "")))
        seeker_uuid = uuid.UUID(str(payload.get("seeker_id", "")))
        session_uuid = uuid.UUID(str(payload.get("session_id", "")))
        round_uuid = uuid.UUID(str(payload.get("round_id", "")))
    except (ValueError, TypeError, AttributeError):
        return None, (401, "invalid_token", "Invalid access token")

    attempt = (
        ApplicantRoundAttempt.objects.select_related(
            "candidate", "round", "round__session", "round__session__company"
        )
        .filter(id=attempt_uuid)
        .first()
    )
    if attempt is None:
        return None, (401, "invalid_token", "Invalid access token")

    if (
        str(attempt.candidate.session_id) != str(attempt.round.session_id)
        or str(attempt.round.session_id) != str(session_uuid)
    ):
        return None, (403, "session_mismatch", "Attempt does not belong to a valid session")

    if str(attempt.round_id) != str(round_uuid):
        return None, (401, "invalid_token", "Invalid access token")

    owns_application = JobApplication.objects.filter(
        seeker_id=seeker_uuid,
        session_id=attempt.round.session_id,
        candidate_id=attempt.candidate_id,
        seeker__is_active=True,
        seeker__is_banned=False,
    ).exists()
    if not owns_application:
        return None, (401, "invalid_token", "Invalid access token")

    if attempt.token_revoked_at is not None:
        return None, (401, "token_revoked", "Test access token has been revoked")

    check_time = now or timezone.now()
    if attempt.token_expires_at is None or attempt.token_expires_at <= check_time:
        return None, (401, "token_expired", "Test access token has expired")

    return attempt, None


def _parse_iso_aware(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_aware(value)
    parsed = parse_datetime(str(value))
    return _ensure_aware(parsed) if parsed is not None else None


def build_candidate_timeline(
    app,
    candidate,
    attempts: Optional[Iterable] = None,
    now: Optional[datetime] = None,
) -> List[dict]:
    """
    Phase 3C.4 — Synthesize a newest-first, candidate-safe chronological timeline
    from strictly allowlisted events without adding migrations or performing DB writes.

    Explicitly excludes internal notes, verification reviews, audit logs, proctoring
    consents/recordings/events, GPS coordinates, raw/hashed/prefix tokens, email HTML,
    senders, provider metadata, stage actors/reasons/notes, match scores, AI summaries,
    recommendations, transcripts, and unreleased scores.
    """
    _ = now or timezone.now()
    entries: List[Tuple[datetime, int, str, dict]] = []
    app_status = (getattr(app, "status", "") or "").strip().lower() if app is not None else ""
    app_session_id = getattr(app, "session_id", None)

    def _add(event_id: str, event_type: str, title: str, summary: str, dt: Optional[datetime], label: str) -> None:
        aware_dt = _ensure_aware(dt)
        if aware_dt is None:
            return
        entries.append((
            aware_dt,
            _TIMELINE_EVENT_PRIORITY.get(event_type, 0),
            event_id,
            {
                "id": event_id,
                "event_type": event_type,
                "title": title,
                "summary": summary,
                "label": label,
                "timestamp": aware_dt.isoformat(),
            },
        ))

    # 1. Application submitted
    applied_at = getattr(app, "applied_at", None) if app is not None else None
    if applied_at is not None:
        _add(
            f"application_submitted:{app.id}",
            "application_submitted",
            "Application submitted",
            "Your application has been received.",
            applied_at,
            "submitted",
        )

    # 2. Candidate-visible stage transitions (strict allowlist; strip actor/reason/notes/metadata/idempotency_key)
    valid_candidate = (
        candidate is not None
        and (app_session_id is None or getattr(candidate, "session_id", None) == app_session_id)
    )
    if valid_candidate:
        stage_events = (
            CandidateStageEvent.objects.filter(candidate=candidate)
            .only("id", "to_stage", "created_at")
            .order_by("-created_at")
        )
        for evt in stage_events:
            to_stage = (evt.to_stage or "").strip().lower()
            if to_stage == "rejected":
                if app_status == "rejected":
                    stage_title = "Application not selected"
                else:
                    continue
            elif to_stage in _PUBLIC_STAGE_LABELS:
                stage_title = _PUBLIC_STAGE_LABELS[to_stage]
            else:
                continue
            _add(
                f"stage_updated:{evt.id}",
                "stage_updated",
                stage_title,
                "Your application stage was updated.",
                evt.created_at,
                "stage_updated",
            )

    # 3. Assessment attempt lifecycle (strictly neutral; strip all token/score/AI/proctoring fields)
    for att in (attempts or []):
        round_obj = getattr(att, "round", None)
        if app_session_id is not None and round_obj is not None and getattr(round_obj, "session_id", None) != app_session_id:
            continue
        round_name = (getattr(round_obj, "name", "") or "").strip() or "Assessment"

        if getattr(att, "token_expires_at", None) is not None:
            inv_ts = getattr(att, "started_at", None) or (getattr(round_obj, "created_at", None) if round_obj is not None else None)
            _add(
                f"assessment_invited:{att.id}",
                "assessment_invited",
                f"Assessment invitation issued: {round_name}",
                "An assessment invitation was issued for this stage.",
                inv_ts,
                "invitation_available",
            )

        started_at = getattr(att, "started_at", None)
        if started_at is not None:
            _add(
                f"assessment_started:{att.id}",
                "assessment_started",
                f"Started {round_name}",
                "Assessment attempt started.",
                started_at,
                "started",
            )

        submitted_at = getattr(att, "submitted_at", None)
        if submitted_at is not None:
            _add(
                f"assessment_submitted:{att.id}",
                "assessment_submitted",
                f"Submitted {round_name} — pending review",
                "Your submission was received and is pending human review.",
                submitted_at,
                "pending_review",
            )

        if is_attempt_released_to_candidate(att):
            approved_dt = _parse_iso_aware(get_release_meta(att).get("approved_at"))
            _add(
                f"result_released:{att.id}",
                "result_released",
                f"Result released for {round_name}",
                "Approved feedback is available in your application.",
                approved_dt,
                "released",
            )

    # 4. Sent non-test allowlisted emails (neutral title only; strip HTML/sender/error/metadata/provider_request_id)
    if valid_candidate:
        email_logs = (
            RecruitmentEmailLog.objects.filter(
                candidate=candidate,
                is_test_send=False,
                status="sent",
            )
            .only("id", "template_type", "template_slug", "created_at", "session_id")
            .order_by("-created_at")
        )
        for log in email_logs:
            if app_session_id is not None and log.session_id is not None and log.session_id != app_session_id:
                continue
            t_type = (log.template_type or "").strip().lower()
            t_slug = (log.template_slug or "").strip().lower()
            if t_slug == "assessment_result_release":
                email_title = "Assessment result update email sent"
            elif t_type in _PUBLIC_EMAIL_TEMPLATE_TITLES:
                email_title = _PUBLIC_EMAIL_TEMPLATE_TITLES[t_type]
            else:
                continue
            _add(
                f"email_sent:{log.id}",
                "email_sent",
                email_title,
                "An update email was sent to your registered email address.",
                log.created_at,
                "sent",
            )

    entries.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in entries]
