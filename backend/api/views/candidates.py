import os
import json
import logging
import ast
import re
import uuid
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db import transaction
from django.db.models import Q, F
from django.utils import timezone

from api.models import Company, Session, SessionRound, Candidate, CandidateStageEvent, JobApplication, Notification
from api.decorators import require_api_key
from models.schemas import success_response, error_response
from api.services.email_service import (
    send_status_update_to_seeker,
    send_round_unlocked_to_seeker,
    send_round_completed_to_recruiter,
    send_high_match_alert_to_recruiter,
    send_offer_letter_email,
)

logger = logging.getLogger(__name__)

def _get_skill_name(s):
    if not s:
        return ""
    if isinstance(s, dict):
        return s.get("canonical_skill") or s.get("skill") or s.get("raw_skill") or s.get("name") or str(s)
    if isinstance(s, str):
        s_trimmed = s.strip()
        if s_trimmed.startswith("{") and s_trimmed.endswith("}"):
            try:
                parsed = ast.literal_eval(s_trimmed)
                if isinstance(parsed, dict):
                    return parsed.get("canonical_skill") or parsed.get("skill") or parsed.get("raw_skill") or parsed.get("name") or s_trimmed
            except Exception:
                m = re.search(r"'(?:canonical_skill|raw_skill|skill|name)':\s*'([^']+)'", s_trimmed)
                if m:
                    return m.group(1)
                m2 = re.search(r'"(?:canonical_skill|raw_skill|skill|name)":\s*"([^"]+)"', s_trimmed)
                if m2:
                    return m2.group(1)
        return s
    return str(s)

def clean_candidate_name(raw_name):
    if not raw_name:
        return "Unknown Candidate"
    # Replace file extensions
    name = re.sub(r'\.[a-zA-Z0-9]+$', '', raw_name)
    # Check if it has a pattern like '_resume_XX_name' or '_resume_name'
    match = re.search(r'_resume_(?:[0-9]+_)?([a-zA-Z_]+)$', name, re.IGNORECASE)
    if match:
        name_part = match.group(1)
        # Convert 'sara_williams' to 'Sara Williams'
        return " ".join([word.capitalize() for word in name_part.split("_") if word])
    # Fallback to general cleaning: strip UUIDs or hash-like parts
    # e.g., if it starts with 36-char uuid
    if re.match(r'^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}_', name):
        name = name[37:]
    # Replace underscores and hyphens
    name = name.replace("_", " ").replace("-", " ")
    # Capitalize words
    return " ".join([word.capitalize() for word in name.split() if word])


ALLOWED_CANDIDATE_SORT_FIELDS = {
    "match_score",
    "name",
    "created_at",
    "updated_at",
    "total_experience_years",
    "current_round_index",
    "status",
    "pipeline_stage",
}


def _infer_pipeline_stage_for_round(rounds, round_order):
    """Map a numeric session round to the closest CandidateStage enum value."""
    target = None
    for r in (rounds or []):
        if not isinstance(r, dict):
            continue
        try:
            if int(r.get("order")) == int(round_order):
                target = r
                break
        except (ValueError, TypeError):
            continue
    if not target:
        return "final_selection"
    rtype = str(target.get("round_type") or "").strip().lower()
    name_lower = str(target.get("name") or "").strip().lower()
    if rtype == "mcq" or "aptitude" in name_lower or "mcq" in name_lower:
        return "aptitude"
    if rtype == "coding" or "coding" in name_lower or "programming" in name_lower:
        return "coding"
    if rtype == "interview" or "interview" in name_lower:
        if "ai" not in name_lower and any(k in name_lower for k in ("human", "panel", "hiring manager", "onsite")):
            return "human_interview"
        return "ai_interview"
    if "offer" in name_lower:
        return "offer"
    if "final" in name_lower or "selection" in name_lower:
        return "final_selection"
    return "final_selection"


def _serialize_candidate_summary(c, session_min_score=None):
    match_details = c.match_details or {}
    norm_skills = c.normalized_skills or []
    raw_data = c.raw_resume_data or {}
    
    # Check if raw_resume_data contains 'parsed' key
    parsed = raw_data.get("parsed", raw_data)

    experience = parsed.get("experience", [])
    education = parsed.get("education", [])
    current_role = parsed.get("current_role")
    linkedin_url = parsed.get("linkedin_url")
    github_url = parsed.get("github_url")

    matched_set = set(s.lower() for s in match_details.get("matched_skills", []))
    missing_set = set(s.lower() for s in match_details.get("missing_skills", []))
    
    other_skills = []
    for s in norm_skills:
        name = _get_skill_name(s)
        if name and name.lower() not in matched_set and name.lower() not in missing_set:
            other_skills.append(name)

    from api.services.private_documents import build_signed_document_url
    photo_url = build_signed_document_url("candidate_photo", c.id) if c.resume_photo_path else None
    resume_url = build_signed_document_url("candidate_resume", c.id) if c.resume_file_path else None

    result = {
        "id": str(c.id),
        "name": clean_candidate_name(c.name),
        "email": c.email,
        "phone": c.phone,
        "location": c.location,
        "photo_url": photo_url,
        "resume_url": resume_url,
        "match_score": c.match_score,
        "skill_score": match_details.get("skill_score"),
        "experience_score": match_details.get("experience_score"),
        "location_score": match_details.get("location_score"),
        "matched_skills": match_details.get("matched_skills", []),
        "missing_skills": match_details.get("missing_skills", []),
        "other_skills": other_skills[:10],
        "recommendation": c.recommendation,
        "total_experience_years": c.total_experience_years,
        "experience_years": c.total_experience_years,
        "current_role": current_role,
        "linkedin_url": linkedin_url,
        "github_url": github_url,
        "experience": experience,
        "education": education,
        "normalized_skills": [_get_skill_name(s) for s in norm_skills] if norm_skills else [],
        "current_round_index": c.current_round_index,
        "round_index": c.current_round_index,
        "raw_resume_data": parsed,
        "status": c.status,
        "pipeline_stage": c.pipeline_stage,
        "version": c.version,
        "source": c.source,
        "created_at": c.created_at.isoformat() if c.created_at else None
    }
    if session_min_score is not None:
        result["session_min_score"] = session_min_score
    return result

@csrf_exempt
@require_api_key
def list_candidates(request, session_id):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    # Verify session ownership to prevent IDOR
    if not Session.objects.filter(id=session_id, company_id=request.company.id).exists():
        return JsonResponse(error_response("Session not found or access denied"), status=403)
        
    try:
        round_index_val = request.GET.get("round_index")
        round_index = int(round_index_val) if round_index_val is not None else None
        
        status = request.GET.get("status")
        
        min_score_val = request.GET.get("min_score")
        min_score = float(min_score_val) if min_score_val is not None else None
        
        max_score_val = request.GET.get("max_score")
        max_score = float(max_score_val) if max_score_val is not None else None
        
        location = request.GET.get("location")
        search = request.GET.get("search")
        skill = (request.GET.get("skill") or "").strip().lower()
        
        sort_by = request.GET.get("sort_by", "match_score")
        sort_order = request.GET.get("sort_order", "desc")
        
        page = max(1, int(request.GET.get("page", 1)))
        per_page = max(1, min(int(request.GET.get("per_page", 50)), 200))

        # Fetch session's min_match_score from criteria
        session_obj = Session.objects.filter(id=session_id).first()
        session_criteria = (session_obj.criteria or {}) if session_obj else {}
        session_min_score = session_criteria.get("min_match_score", 0)

        query = Candidate.objects.filter(session_id=session_id, deleted_at__isnull=True)

        if round_index is not None:
            if round_index <= 1:
                query = query.filter(current_round_index__in=[0, round_index])
            else:
                query = query.filter(current_round_index=round_index)
        
        if status:
            status_list = [s.strip() for s in status.split(",") if s.strip()]
            if len(status_list) == 1:
                query = query.filter(status=status_list[0])
            else:
                query = query.filter(status__in=status_list)
                
        if min_score is not None:
            query = query.filter(match_score__gte=min_score)
        if max_score is not None:
            query = query.filter(match_score__lte=max_score)
        if location:
            query = query.filter(location__icontains=location)
        if search:
            query = query.filter(Q(name__icontains=search) | Q(email__icontains=search))

        # Check sorting field
        if sort_by not in ALLOWED_CANDIDATE_SORT_FIELDS:
            sort_by = "match_score"
            
        if sort_order == "asc":
            query = query.order_by(F(sort_by).asc(nulls_last=True))
        else:
            query = query.order_by(F(sort_by).desc(nulls_last=True))

        offset = (page - 1) * per_page
        if skill:
            matched_candidates = [
                c for c in query
                if any(skill in _get_skill_name(s).lower() for s in (c.normalized_skills or []) if s)
            ]
            total = len(matched_candidates)
            candidates = matched_candidates[offset:offset + per_page]
        else:
            total = query.count()
            candidates = query[offset:offset + per_page]

        total_hired = Candidate.objects.filter(session_id=session_id, deleted_at__isnull=True, status="hired").count()
        total_rejected = Candidate.objects.filter(session_id=session_id, deleted_at__isnull=True, status="rejected").count()

        return JsonResponse(success_response({
            "candidates": [_serialize_candidate_summary(c, session_min_score=session_min_score) for c in candidates],
            "total": total,
            "total_hired": total_hired,
            "total_rejected": total_rejected,
            "page": page,
            "per_page": per_page,
            "pages": (total + per_page - 1) // per_page if per_page > 0 else 0
        }))
    except Exception as e:
        logger.error("list_candidates error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def get_candidate(request, session_id, cand_id):
    """Handles GET (retrieve) and DELETE (delete) for a single candidate."""
    # Verify session ownership to prevent IDOR
    if not Session.objects.filter(id=session_id, company_id=request.company.id).exists():
        return JsonResponse(error_response("Session not found or access denied"), status=403)
        
    try:
        candidate = Candidate.objects.filter(id=cand_id, session_id=session_id, deleted_at__isnull=True).first()
        if not candidate:
            return JsonResponse(error_response("Candidate not found"), status=404)

        if request.method == "DELETE":
            candidate.deleted_at = timezone.now()
            candidate.save(update_fields=['deleted_at'])
            return JsonResponse(success_response({"message": "Candidate moved to trash"}))

        if request.method == "GET":
            parsed = candidate.raw_resume_data or {}
            inner_parsed = parsed.get("parsed", parsed)
            
            from api.services.private_documents import build_signed_document_url
            photo_url = build_signed_document_url("candidate_photo", candidate.id) if candidate.resume_photo_path else None
            resume_url = build_signed_document_url("candidate_resume", candidate.id) if candidate.resume_file_path else None

            return JsonResponse(success_response({
                "id": str(candidate.id),
                "name": candidate.name,
                "email": candidate.email,
                "phone": candidate.phone,
                "location": candidate.location,
                "photo_url": photo_url,
                "resume_url": resume_url,
                "match_score": candidate.match_score,
                "match_details": candidate.match_details,
                "recommendation": candidate.recommendation,
                "total_experience_years": candidate.total_experience_years,
                "normalized_skills": candidate.normalized_skills,
                "raw_resume_data": inner_parsed,
                "resume_file_path": resume_url,
                "current_round_index": candidate.current_round_index,
                "status": candidate.status,
                "pipeline_stage": candidate.pipeline_stage,
                "version": candidate.version,
                "source": candidate.source,
                "created_at": candidate.created_at.isoformat() if candidate.created_at else None
            }))

        return JsonResponse(error_response("Method not allowed"), status=405)
    except Exception as e:
        logger.error("get_candidate error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

def _emit_candidate_status_notification(seeker, title: str, message: str, link: str) -> bool:
    """Create a neutral, deduplicated recruiter-action notification for a seeker."""
    try:
        clean_title = (title or "Application Status Updated")[:255]
        clean_link = (link or "")[:500]
        if Notification.objects.filter(
            seeker_id=seeker.id,
            type="status_updated",
            title=clean_title,
            message=message,
            link=clean_link,
        ).exists():
            return False
        Notification.objects.create(
            seeker=seeker,
            type="status_updated",
            title=clean_title,
            message=message,
            link=clean_link,
        )
        return True
    except Exception as notif_err:
        logger.warning(
            "Candidate status notification failed (seeker=%s): %s",
            getattr(seeker, "id", ""),
            type(notif_err).__name__,
        )
        return False


@csrf_exempt
@require_api_key
def candidate_action(request, session_id, cand_id):
    if request.method != "PATCH":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    # Verify session ownership to prevent IDOR
    if not Session.objects.filter(id=session_id, company_id=request.company.id).exists():
        return JsonResponse(error_response("Session not found or access denied"), status=403)
        
    try:
        session = Session.objects.filter(id=session_id, company_id=request.company.id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        candidate = Candidate.objects.filter(id=cand_id, session_id=session_id, deleted_at__isnull=True).first()
        if not candidate:
            return JsonResponse(error_response("Candidate not found"), status=404)

        is_multipart = request.content_type.startswith('multipart/form-data') if hasattr(request, 'content_type') else request.META.get('CONTENT_TYPE', '').startswith('multipart/form-data')
        if is_multipart:
            if request.method == "PATCH":
                request.method = "POST"
                request._load_post_and_files()
                request.method = "PATCH"
            action = request.POST.get("action")
        else:
            data = json.loads(request.body)
            action = data.get("action")

        if not action:
            return JsonResponse(error_response("action is required"), status=400)

        rounds = session.rounds or []
        max_round = max([r.get("order", 1) for r in rounds]) if rounds else 1

        prior_round_order = candidate.current_round_index
        prior_candidate_status = candidate.status

        offer_letter_path = None
        pending_offer_upload = None
        next_sr = None  # intentionally unused; round invitations are issued explicitly via generate_test_links
        if action == "forward":
            if candidate.current_round_index >= max_round:
                return JsonResponse(error_response("Already at last round"), status=400)
            new_round_index = candidate.current_round_index + 1
            new_candidate_status = "forwarded"
            new_pipeline_stage = _infer_pipeline_stage_for_round(rounds, new_round_index)

            # Phase 3A.1: Do NOT silently create a hashed attempt and discard its raw token here.
            # Issue single-round invitations explicitly via generate_test_links(round_id=...)
            # so the raw token can be delivered once without creating dead attempts.

        elif action == "reject":
            new_round_index = candidate.current_round_index
            new_candidate_status = "rejected"
            new_pipeline_stage = "rejected"

        elif action == "hire":
            if rounds and candidate.current_round_index < max_round:
                return JsonResponse(error_response("Can only hire from last round"), status=400)
            new_round_index = candidate.current_round_index
            new_candidate_status = "hired"
            new_pipeline_stage = "hired"

            # Validate uploaded offer letter BEFORE mutating candidate/session or writing to disk
            offer_file = request.FILES.get("offer_letter") or request.FILES.get("file")
            if offer_file:
                if offer_file.size > 10 * 1024 * 1024:
                    return JsonResponse(error_response("Offer letter file size must be under 10MB"), status=400)
                allowed_ext = (".pdf", ".docx", ".doc", ".txt", ".png", ".jpg", ".jpeg")
                raw_offer_name = str(offer_file.name or "")
                if "\x00" in raw_offer_name or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_offer_name):
                    return JsonResponse(error_response("Invalid offer letter filename"), status=400)
                safe_offer_name = os.path.basename(raw_offer_name.replace("\\", "/")).strip()
                if (
                    safe_offer_name in ("", ".", "..")
                    or not re.match(r'^[^<>:"/\\|?*\x00-\x1f\x7f]+$', safe_offer_name)
                ):
                    return JsonResponse(error_response("Invalid offer letter filename"), status=400)
                offer_stem, offer_ext = os.path.splitext(safe_offer_name)
                if not offer_stem or offer_stem in (".", "..") or offer_ext.lower() not in allowed_ext:
                    return JsonResponse(error_response("Only PDF, DOCX, DOC, TXT, PNG, JPG, or JPEG offer letters are accepted"), status=400)

                upload_root = os.getenv("UPLOAD_DIR", "uploads")
                offer_dir = os.path.join(upload_root, "offer_letters")
                try:
                    abs_offer_dir = os.path.abspath(offer_dir)
                    fname = f"{uuid.uuid4()}_{safe_offer_name}"
                    candidate_offer_path = os.path.join(offer_dir, fname)
                    if os.path.commonpath([abs_offer_dir, os.path.abspath(candidate_offer_path)]) != abs_offer_dir:
                        return JsonResponse(error_response("Invalid offer letter filename"), status=400)
                except (ValueError, TypeError):
                    return JsonResponse(error_response("Invalid offer letter filename"), status=400)
                pending_offer_upload = (offer_file, offer_dir, abs_offer_dir, candidate_offer_path)

        else:
            return JsonResponse(error_response("Invalid action. Use: forward, reject, hire"), status=400)

        # Phase 3C.9: Check future result_announcement_date BEFORE mutating candidate/session,
        # writing offer files, creating notifications, or dispatching emails.
        from django.utils.dateparse import parse_datetime
        from django.utils.timezone import is_aware, make_aware

        announcement_time = None
        for r in rounds:
            if not isinstance(r, dict):
                continue
            try:
                if int(r.get("order")) == int(prior_round_order):
                    ann_date = r.get("result_announcement_date")
                    if ann_date:
                        dt = parse_datetime(ann_date)
                        if dt:
                            if not is_aware(dt):
                                dt = make_aware(dt)
                            announcement_time = dt
                    break
            except (ValueError, TypeError):
                continue

        if announcement_time and announcement_time > timezone.now():
            # Phase 3C.8/3C.9: Do NOT schedule legacy release_round_results task, and do NOT
            # prematurely advance candidate/session/application state or write offer files.
            # Delayed releases must go through explicit recruiter/Phase 3B approval.
            logger.warning(
                "Delayed candidate action deferred pending explicit Phase 3B release approval "
                "(candidate=%s, action=%s, round=%s).",
                candidate.id,
                action,
                prior_round_order,
            )
            return JsonResponse(success_response({
                "id": str(candidate.id),
                "name": candidate.name,
                "status": candidate.status,
                "current_round_index": candidate.current_round_index,
                "deferred": True,
                "code": "result_announcement_pending",
                "announcement_date": announcement_time.isoformat(),
                "message": "Result announcement is scheduled for a future date; explicit Phase 3B release approval is required before transitioning this candidate.",
            }), status=200)

        if pending_offer_upload is not None:
            offer_file, offer_dir, abs_offer_dir, candidate_offer_path = pending_offer_upload
            os.makedirs(offer_dir, exist_ok=True)
            try:
                if os.path.commonpath([abs_offer_dir, os.path.abspath(candidate_offer_path)]) != abs_offer_dir:
                    return JsonResponse(error_response("Invalid offer letter filename"), status=400)
            except (ValueError, TypeError):
                return JsonResponse(error_response("Invalid offer letter filename"), status=400)
            with open(candidate_offer_path, "wb+") as f:
                for chunk in offer_file.chunks():
                    f.write(chunk)
            offer_letter_path = candidate_offer_path

        changed_by = str(getattr(request.company, "email", None) or getattr(request.company, "id", "recruiter"))[:255]
        now = timezone.now()
        with transaction.atomic():
            locked = Candidate.objects.select_for_update().get(id=candidate.id)
            prior_pipeline_stage = locked.pipeline_stage or "applied"
            is_duplicate_candidate_terminal = (
                action in ("reject", "hire")
                and locked.status == new_candidate_status
                and prior_pipeline_stage == new_pipeline_stage
            )
            if not is_duplicate_candidate_terminal:
                Candidate.objects.filter(id=candidate.id).update(
                    current_round_index=new_round_index,
                    status=new_candidate_status,
                    pipeline_stage=new_pipeline_stage,
                    version=F("version") + 1,
                    updated_at=now,
                )
                CandidateStageEvent.objects.create(
                    candidate=locked,
                    from_stage=prior_pipeline_stage,
                    to_stage=new_pipeline_stage,
                    changed_by=changed_by,
                    actor_type="recruiter",
                    reason=f"Recruiter action: {action}",
                    metadata={
                        "action": action,
                        "from_round_index": prior_round_order,
                        "to_round_index": new_round_index,
                    },
                    created_at=now,
                )
            candidate.refresh_from_db(fields=["current_round_index", "status", "pipeline_stage", "version"])

        # A single hire must NEVER globally set session.status = "completed".

        # ── Notify job seeker if this candidate came from platform apply ──────
        try:
            app = JobApplication.objects.filter(candidate=candidate).select_related('seeker').first()
            if app and app.seeker:
                seeker = app.seeker
                
                # Save offer letter path if uploaded
                if offer_letter_path:
                    app.offer_letter_path = offer_letter_path
                    app.save(update_fields=['offer_letter_path'])
                
                status_map = {
                    'hire': 'hired',
                    'reject': 'rejected',
                    'forward': 'shortlisted',
                    'offer': 'shortlisted',
                }
                notify_status = status_map.get(action)
                if notify_status:
                    prior_app_status = app.status
                    is_duplicate_terminal = (
                        action in ("reject", "hire")
                        and prior_candidate_status == candidate.status
                        and prior_app_status == notify_status
                    )
                    if prior_app_status != notify_status and prior_app_status != "withdrawn":
                        app.status = notify_status
                        app.save(update_fields=['status'])

                    if is_duplicate_terminal:
                        logger.info(
                            "Skipping duplicate %s notification/email for app=%s (status already %s).",
                            action,
                            app.id,
                            notify_status,
                        )
                    else:
                        # Compute rich details for notification and email (Phase 3A.2: properly scoped)
                        company_name = (
                            session.company.name
                            if (session.company and session.company.name)
                            else "Between Partner"
                        )

                        prior_sr = SessionRound.objects.filter(session=session, round_number=prior_round_order).first()
                        prior_round_name = prior_sr.name if prior_sr else f"Round {prior_round_order}"

                        current_sr = SessionRound.objects.filter(session=session, round_number=candidate.current_round_index).first()
                        current_round_name = current_sr.name if current_sr else f"Round {candidate.current_round_index}"

                        # Phase 3A: never embed raw invitation tokens in Notification.link or emails.
                        test_link = None
                        notif_link = f"/jobs/applications?app_id={app.id}"

                        # Phase 3C.7: Neutral, factual recruiter-action notification (no AI match score
                        # or premature shortlist claims), deduplicated per exact notification event.
                        if action == 'forward':
                            notif_title = f"Application Stage Updated: {current_round_name} — {session.job_title}"[:255]
                            notif_msg = (
                                f"A recruiter updated your application for {session.job_title} at {company_name} "
                                f"to {current_round_name}. Open your application to view details."
                            )
                        else:
                            notif_title = f"Application Status Updated: {session.job_title} at {company_name}"[:255]
                            round_note = f" ({current_round_name})" if current_round_name else ""
                            notif_msg = (
                                f"A recruiter updated your application status for {session.job_title} at {company_name}"
                                f"{round_note} to {notify_status.title()}. Open your application to view details."
                            )

                        # Create deduplicated neutral in-app notification
                        _emit_candidate_status_notification(
                            seeker=seeker,
                            title=notif_title,
                            message=notif_msg,
                            link=notif_link,
                        )

                        # S1: Dead branch (next_sr is always None); retained for backward patch compatibility.
                        if action == 'forward' and next_sr:
                            try:
                                result_date_str = None
                                for r in rounds:
                                    try:
                                        if int(r.get('order', 0)) == candidate.current_round_index:
                                            result_date_str = r.get('result_announcement_date')
                                            break
                                    except (ValueError, TypeError):
                                        continue
                                send_round_unlocked_to_seeker(
                                    seeker_email=seeker.email,
                                    seeker_name=seeker.full_name,
                                    job_title=session.job_title,
                                    company_name=company_name,
                                    round_name=next_sr.name,
                                    round_type=next_sr.round_type or 'assessment',
                                    test_link=test_link,
                                    result_date=result_date_str,
                                )
                            except Exception as s1_err:
                                logger.warning(
                                    'S1 round-unlocked email failed (app=%s): %s',
                                    app.id,
                                    type(s1_err).__name__,
                                )

                        # Send recruiter-triggered status email without internal AI match score
                        try:
                            send_status_update_to_seeker(
                                seeker_email=seeker.email,
                                seeker_name=seeker.full_name,
                                job_title=session.job_title,
                                company_name=company_name,
                                new_status=notify_status,
                                current_round_name=current_round_name,
                                previous_round_name=prior_round_name if action == 'forward' else None,
                                location=(session.criteria.get("location") if (isinstance(session.criteria, dict) and session.criteria.get("location")) else None),
                                test_link=test_link,
                            )
                        except Exception as status_err:
                            logger.warning(
                                'Status update email failed (app=%s): %s',
                                app.id,
                                type(status_err).__name__,
                            )

                        # Trigger official Offer Letter Email if status is hired
                        if notify_status == 'hired':
                            try:
                                send_offer_letter_email(
                                    to_email=seeker.email,
                                    seeker_name=seeker.full_name,
                                    job_title=session.job_title,
                                    company_name=company_name,
                                )
                            except Exception as offer_err:
                                logger.warning(
                                    'Offer letter email failed (app=%s): %s',
                                    app.id,
                                    type(offer_err).__name__,
                                )
        except Exception as notify_err:
            logger.warning('Notification error for candidate action: %s', type(notify_err).__name__)
        # ─────────────────────────────────────────────────────────────────────

        return JsonResponse(success_response({
            "id": str(candidate.id),
            "name": candidate.name,
            "status": candidate.status,
            "pipeline_stage": candidate.pipeline_stage,
            "version": candidate.version,
            "current_round_index": candidate.current_round_index
        }))
    except Exception as e:
        logger.error("candidate_action error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

# delete_candidate is now handled inside get_candidate (DELETE method dispatch)

@csrf_exempt
@require_api_key
def bulk_reject(request, session_id):
    if request.method != "DELETE":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    # Verify session ownership to prevent IDOR
    if not Session.objects.filter(id=session_id, company_id=request.company.id).exists():
        return JsonResponse(error_response("Session not found or access denied"), status=403)
        
    try:
        data = json.loads(request.body)
        candidate_ids = data.get("candidate_ids", [])
        if not candidate_ids:
            return JsonResponse(error_response("candidate_ids list is required"), status=400)

        valid_ids = []
        for cid in candidate_ids:
            try:
                valid_ids.append(uuid.UUID(str(cid)))
            except (ValueError, TypeError, AttributeError):
                return JsonResponse(error_response("Invalid candidate ID in candidate_ids"), status=400)

        changed_by = str(getattr(request.company, "email", None) or getattr(request.company, "id", "recruiter"))[:255]
        now = timezone.now()
        with transaction.atomic():
            targets = list(
                Candidate.objects.select_for_update().filter(
                    id__in=valid_ids,
                    session_id=session_id,
                    deleted_at__isnull=True,
                )
            )
            to_update = [c for c in targets if c.status != "rejected" or c.pipeline_stage != "rejected"]
            updated_ids = [c.id for c in to_update]
            if updated_ids:
                Candidate.objects.filter(id__in=updated_ids).update(
                    status="rejected",
                    pipeline_stage="rejected",
                    version=F("version") + 1,
                    updated_at=now,
                )
                JobApplication.objects.filter(
                    candidate_id__in=updated_ids
                ).exclude(status__in=("rejected", "withdrawn", "hired")).update(status="rejected", updated_at=now)
                for c in to_update:
                    CandidateStageEvent.objects.create(
                        candidate=c,
                        from_stage=c.pipeline_stage or "applied",
                        to_stage="rejected",
                        changed_by=changed_by,
                        actor_type="recruiter",
                        reason="Recruiter bulk reject",
                        metadata={"action": "bulk_reject"},
                        created_at=now,
                    )
            updated = len(updated_ids)

        return JsonResponse(success_response({"rejected_count": updated}))
    except Exception as e:
        logger.error("bulk_reject error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def list_candidates_no_session(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        session_ids = Session.objects.filter(company_id=request.company.id).values_list('id', flat=True)
        round_index_val = request.GET.get("round_index")
        round_index = int(round_index_val) if round_index_val is not None else None
        status = request.GET.get("status")
        min_score_val = request.GET.get("min_score")
        min_score = float(min_score_val) if min_score_val is not None else None
        max_score_val = request.GET.get("max_score")
        max_score = float(max_score_val) if max_score_val is not None else None
        location = request.GET.get("location")
        search = request.GET.get("search")
        sort_by = request.GET.get("sort_by", "match_score")
        sort_order = request.GET.get("sort_order", "desc")
        page = int(request.GET.get("page", 1))
        per_page = int(request.GET.get("per_page", 50))

        query = Candidate.objects.filter(session_id__in=session_ids, deleted_at__isnull=True)

        if round_index is not None:
            if round_index <= 1:
                query = query.filter(current_round_index__in=[0, round_index])
            else:
                query = query.filter(current_round_index=round_index)
        
        if status:
            status_list = [s.strip() for s in status.split(",") if s.strip()]
            if len(status_list) == 1:
                query = query.filter(status=status_list[0])
            else:
                query = query.filter(status__in=status_list)
                
        if min_score is not None:
            query = query.filter(match_score__gte=min_score)
        if max_score is not None:
            query = query.filter(match_score__lte=max_score)
        if location:
            query = query.filter(location__icontains=location)
        if search:
            query = query.filter(Q(name__icontains=search) | Q(email__icontains=search))

        if sort_by not in ALLOWED_CANDIDATE_SORT_FIELDS:
            sort_by = "match_score"
            
        if sort_order == "asc":
            query = query.order_by(F(sort_by).asc(nulls_last=True))
        else:
            query = query.order_by(F(sort_by).desc(nulls_last=True))

        total = query.count()
        offset = (page - 1) * per_page
        candidates = query[offset:offset+per_page]

        total_hired = Candidate.objects.filter(session_id__in=session_ids, deleted_at__isnull=True, status="hired").count()
        total_rejected = Candidate.objects.filter(session_id__in=session_ids, deleted_at__isnull=True, status="rejected").count()

        return JsonResponse(success_response({
            "candidates": [_serialize_candidate_summary(c) for c in candidates],
            "total": total,
            "total_hired": total_hired,
            "total_rejected": total_rejected,
            "page": page,
            "per_page": per_page,
            "pages": (total + per_page - 1) // per_page if per_page > 0 else 0
        }))
    except Exception as e:
        logger.error("list_candidates_no_session error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def get_candidate_no_session(request, cand_id):
    try:
        try:
            cand_uuid = uuid.UUID(str(cand_id))
        except (ValueError, TypeError, AttributeError):
            return JsonResponse(error_response("Candidate not found"), status=404)

        session_ids = Session.objects.filter(company_id=request.company.id).values_list('id', flat=True)
        candidate = Candidate.objects.filter(id=cand_uuid, session_id__in=session_ids, deleted_at__isnull=True).first()
        if not candidate:
            return JsonResponse(error_response("Candidate not found"), status=404)

        if request.method == "DELETE":
            candidate.deleted_at = timezone.now()
            candidate.save(update_fields=['deleted_at'])
            return JsonResponse(success_response({"message": "Candidate moved to trash"}))

        if request.method == "GET":
            parsed = candidate.raw_resume_data or {}
            inner_parsed = parsed.get("parsed", parsed)
            
            from api.services.private_documents import build_signed_document_url
            photo_url = build_signed_document_url("candidate_photo", candidate.id) if candidate.resume_photo_path else None
            resume_url = build_signed_document_url("candidate_resume", candidate.id) if candidate.resume_file_path else None

            return JsonResponse(success_response({
                "id": str(candidate.id),
                "name": candidate.name,
                "email": candidate.email,
                "phone": candidate.phone,
                "location": candidate.location,
                "photo_url": photo_url,
                "resume_url": resume_url,
                "match_score": candidate.match_score,
                "match_details": candidate.match_details,
                "recommendation": candidate.recommendation,
                "total_experience_years": candidate.total_experience_years,
                "normalized_skills": candidate.normalized_skills,
                "raw_resume_data": inner_parsed,
                "resume_file_path": resume_url,
                "current_round_index": candidate.current_round_index,
                "status": candidate.status,
                "pipeline_stage": candidate.pipeline_stage,
                "version": candidate.version,
                "source": candidate.source,
                "created_at": candidate.created_at.isoformat() if candidate.created_at else None
            }))

        return JsonResponse(error_response("Method not allowed"), status=405)
    except Exception as e:
        logger.error("get_candidate_no_session error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def candidate_clusters(request, session_id):
    """
    GET /api/v1/sessions/<session_id>/candidate-clusters
    Clusters session candidates based on their skills, experience descriptions, and summaries.
    Uses TF-IDF Vectorizer and KMeans clustering from scikit-learn.
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    # Verify session ownership to prevent IDOR
    if not Session.objects.filter(id=session_id, company_id=request.company.id).exists():
        return JsonResponse(error_response("Session not found or access denied"), status=403)

    try:
        # Verify session exists
        session = Session.objects.filter(id=session_id, company_id=request.company.id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        # Get all non-deleted candidates for this session
        candidates = Candidate.objects.filter(session_id=session_id, deleted_at__isnull=True)
        cand_count = candidates.count()

        if cand_count < 3:
            return JsonResponse(success_response({
                "message": "At least 3 candidates are required to perform clustering analysis.",
                "clusters": []
            }))

        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.cluster import KMeans

        text_list = []
        candidates_info = []

        for c in candidates:
            # 1. Normalize/collect skills
            skills_list = []
            for s in (c.normalized_skills or []):
                if isinstance(s, dict):
                    skills_list.append(s.get("canonical_skill") or s.get("skill") or s.get("raw_skill") or "")
                else:
                    skills_list.append(str(s))
            skills_str = " ".join([sk for sk in skills_list if sk])

            # 2. Extract professional summary
            parsed = c.raw_resume_data or {}
            inner_parsed = parsed.get("parsed", parsed)
            summary = inner_parsed.get("professional_summary") or inner_parsed.get("summary") or ""

            # 3. Extract experience descriptions and roles
            experience_roles = []
            for exp in inner_parsed.get("experience", []):
                role = exp.get("role") or exp.get("title") or ""
                desc = exp.get("description") or ""
                experience_roles.append(f"{role} {desc}")
            exp_str = " ".join(experience_roles)

            # Combine everything into a text profile
            profile_text = f"{skills_str} {summary} {exp_str}".strip()
            
            # If candidate profile text is empty, fallback to candidate name and default skills
            if not profile_text:
                profile_text = f"candidate {c.name or ''}"

            text_list.append(profile_text)
            
            # Collect short info for response serialization
            candidates_info.append({
                "id": str(c.id),
                "name": clean_candidate_name(c.name),
                "email": c.email,
                "match_score": c.match_score,
                "recommendation": c.recommendation,
                "skills": [s for s in skills_list if s][:5],
                "total_experience_years": c.total_experience_years
            })

        # Apply TF-IDF Vectorizer
        vectorizer = TfidfVectorizer(stop_words='english', min_df=1)
        tfidf_matrix = vectorizer.fit_transform(text_list)

        # Number of clusters (dynamically set to 3, capped by candidate count)
        n_clusters = min(3, cand_count)
        
        # Fit KMeans clustering
        kmeans = KMeans(n_clusters=n_clusters, random_state=42, n_init='auto')
        kmeans.fit(tfidf_matrix)

        # Get feature words and centroids to name each cluster
        order_centroids = kmeans.cluster_centers_.argsort()[:, ::-1]
        terms = vectorizer.get_feature_names_out()
        
        cluster_names = {}
        for i in range(n_clusters):
            # Extract top 3-4 feature words
            top_words = []
            for ind in order_centroids[i]:
                word = terms[ind]
                # Filter out numbers and common names/unwanted terms
                if not word.isdigit() and len(word) > 2:
                    top_words.append(word)
                if len(top_words) >= 3:
                    break
            cluster_names[i] = ", ".join(top_words).title() if top_words else f"Segment {i+1}"

        # Group candidates by predicted labels
        clusters_data = []
        for cluster_idx in range(n_clusters):
            cands_in_cluster = [
                candidates_info[idx] 
                for idx, label in enumerate(kmeans.labels_) 
                if label == cluster_idx
            ]
            clusters_data.append({
                "cluster_id": cluster_idx,
                "cluster_name": cluster_names[cluster_idx],
                "candidates": cands_in_cluster,
                "count": len(cands_in_cluster)
            })

        return JsonResponse(success_response({
            "message": "Clustering analysis completed successfully.",
            "clusters": clusters_data
        }))

    except Exception as e:
        logger.error("Error in candidate clustering (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

