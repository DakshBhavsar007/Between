"""
Job Seeker Jobs & Applications Views
──────────────────────────────────────
Handles:
  - List public jobs (sessions with status=active)
  - Job detail with AI match score against seeker's resume
  - Apply to a job → creates Candidate + JobApplication + emails + notifications
  - List seeker's applications
  - Notifications CRUD
"""

import os
import json
import logging
import uuid
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone

from api.models import (
    Session,
    Candidate,
    CandidateStageEvent,
    JobApplication,
    Notification,
    JobSeekerAccount,
    SavedJob,
    ApplicantRoundAttempt,
    SessionRound,
)
from api.views.seeker_auth import require_seeker_jwt
from api.services.assessment_invitation_service import SUBMITTED_STATUSES
from api.services.candidate_experience_service import (
    build_candidate_timeline,
    mint_portal_launch_token,
    serialize_candidate_application,
)
from api.services.candidate_pipeline_service import normalize_email, normalize_phone
from api.services.email_service import (
    send_application_received_to_company,
    send_application_confirmation_to_seeker,
    send_high_match_alert_to_recruiter,
)
from api.services.private_documents import sanitize_public_branding_value
from models.schemas import success_response, error_response

logger = logging.getLogger(__name__)


def _parse_job_description_meta(description: str) -> dict:
    """Parses salary, location, and employment type from job description text."""
    meta = {
        "salary_range": "Competitive",
        "location": "Remote",
        "employment_type": "Full-time"
    }
    if not description:
        return meta
    
    import re
    sal_match = re.search(r'(?:SALARY|SALARY RANGE|COMPENSATION|REMUNERATION|PACKAGE|PAY)\s*[:\-]\s*([^\n\r]+)', description, re.IGNORECASE)
    if sal_match:
        meta["salary_range"] = sal_match.group(1).strip()

    loc_match = re.search(r'(?:LOCATION|WORKPLACE|JOB LOCATION|CITY|BASED IN)\s*[:\-]\s*([^\n\r]+)', description, re.IGNORECASE)
    if loc_match:
        meta["location"] = loc_match.group(1).strip()

    type_match = re.search(r'(?:TYPE|EMPLOYMENT TYPE|JOB TYPE)\s*[:\-]\s*([^\n\r]+)', description, re.IGNORECASE)
    if type_match:
        meta["employment_type"] = type_match.group(1).strip()

    # Line by line fallback
    for line in description.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        parts = line.split(":", 1)
        key = parts[0].strip().lower()
        val = parts[1].strip()
        if not val:
            continue
        if meta["salary_range"] == "Competitive" and key in ["salary", "remuneration", "pay", "package", "compensation"]:
            meta["salary_range"] = val
        elif meta["location"] == "Remote" and key in ["location", "job location", "city", "place", "workplace", "based in"]:
            meta["location"] = val
        elif meta["employment_type"] == "Full-time" and key in ["type", "employment type", "employment_type", "job type"]:
            meta["employment_type"] = val

    return meta


def _get_salary_range(session) -> str:
    sal_min = getattr(session, 'min_salary', None)
    sal_max = getattr(session, 'max_salary', None)
    curr = getattr(session, 'salary_currency', None) or 'INR'

    criteria = session.criteria or {}
    if sal_min is None and isinstance(criteria, dict):
        sal_min = criteria.get("salary_min") or criteria.get("min_salary")
    if sal_max is None and isinstance(criteria, dict):
        sal_max = criteria.get("salary_max") or criteria.get("max_salary")
    if not curr and isinstance(criteria, dict):
        curr = criteria.get("salary_currency") or "INR"

    currency_symbols = {
        "USD": "$",
        "INR": "₹",
        "EUR": "€",
        "GBP": "£",
    }
    symbol = currency_symbols.get(curr, curr + " ")

    if sal_min is not None and sal_max is not None:
        try:
            min_val = float(sal_min)
            max_val = float(sal_max)
            if curr == "INR":
                min_lpa = min_val / 100000.0 if min_val >= 1000 else min_val
                max_lpa = max_val / 100000.0 if max_val >= 1000 else max_val
                if min_lpa == max_lpa:
                    return f"₹{min_lpa:.1f}".replace('.0', '') + " LPA"
                return f"₹{min_lpa:.1f} - ₹{max_lpa:.1f} LPA".replace('.0', '')
            else:
                min_k = min_val / 1000.0 if min_val >= 1000 else min_val
                max_k = max_val / 1000.0 if max_val >= 1000 else max_val
                if min_k == max_k:
                    return f"{symbol}{min_k:.1f}k".replace('.0', '')
                return f"{symbol}{min_k:.1f}k - {symbol}{max_k:.1f}k".replace('.0', '')
        except (ValueError, TypeError):
            pass
    elif sal_min is not None:
        try:
            min_val = float(sal_min)
            if curr == "INR":
                min_lpa = min_val / 100000.0 if min_val >= 1000 else min_val
                return f"₹{min_lpa:.1f} LPA+".replace('.0', '')
            else:
                min_k = min_val / 1000.0 if min_val >= 1000 else min_val
                return f"{symbol}{min_k:.1f}k+".replace('.0', '')
        except (ValueError, TypeError):
            pass

    # Fallback check if JD description explicitly mentions salary
    meta = _parse_job_description_meta(session.job_description)
    if meta.get("salary_range") and meta["salary_range"] != "Competitive":
        return meta["salary_range"]

    return meta.get("salary_range", "Not Disclosed")


def _session_to_job(session: Session, match_score=None, applied=False, is_saved=False) -> dict:
    """Serialize a Session as a public job listing."""
    meta = _parse_job_description_meta(session.job_description)
    criteria = session.criteria or {}

    # Extract clean location string without defaulting to "Remote" if specific location exists
    loc = None
    if isinstance(criteria, dict):
        if criteria.get("location"):
            loc = criteria.get("location")
        elif criteria.get("job_location"):
            loc = criteria.get("job_location")
        elif criteria.get("preferred_locations"):
            pl = criteria.get("preferred_locations")
            if isinstance(pl, list) and len(pl) > 0:
                loc = ", ".join(str(p) for p in pl if p)
            elif isinstance(pl, str) and pl.strip():
                loc = pl.strip()

    if not loc or loc.lower() == "remote":
        if meta.get("location") and meta["location"].lower() != "remote":
            loc = meta["location"]

    if not loc:
        loc = meta.get("location") or "Remote"

    return {
        "id": str(session.id),
        "job_title": session.job_title,
        "company_id": str(session.company.id) if session.company else None,
        "company_name": session.company.name if session.company else "Between Partner",
        "company_logo_path": (
            sanitize_public_branding_value(session.company.logo_path, "companies") or None
            if session.company
            else None
        ),
        "job_description": session.job_description[:500] + "..." if len(session.job_description) > 500 else session.job_description,
        "full_description": session.job_description,
        "status": session.status,
        "rounds": len(session.rounds) if session.rounds else 1,
        "inferred_skills": session.inferred_skills or [],
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "match_score": match_score,
        "applied": applied,
        "is_saved": is_saved,
        "applicant_count": session.applicant_count if hasattr(session, "applicant_count") else session.seeker_applications.count(),
        "salary_range": _get_salary_range(session),
        "location": loc,
        "employment_type": criteria.get("employment_type") or meta["employment_type"],
        "workplace_type": criteria.get("workplace_type") or None,
    }


def _get_flat_skills(skills):
    if not skills:
        return []
    
    # If skills is a dictionary, extract the skills lists
    if isinstance(skills, dict):
        skills_list = []
        if "required_skills" in skills:
            skills_list.extend(skills["required_skills"])
        if "nice_to_have_skills" in skills:
            skills_list.extend(skills["nice_to_have_skills"])
        if "skills" in skills:
            skills_list.extend(skills["skills"])
        
        if not skills_list:
            skills_list = list(skills.keys())
        skills = skills_list

    flat = []
    for s in skills:
        if isinstance(s, dict):
            name = s.get("canonical_skill") or s.get("skill") or s.get("raw_skill") or str(s)
            if name:
                flat.append(name)
        elif isinstance(s, str):
            flat.append(s)
    return flat


def _compute_match_score(seeker_skills: list, job_skills: list, session_id: str = "", seeker=None, session=None) -> int:
    """
    Dynamic match score calculation (0–100).
    Uses calculate_unified_match_score to guarantee 100% score equivalence across
    Find Jobs, Seeker Applications, and Recruiter Candidate View.
    """
    if session and seeker:
        try:
            from api.views.jobs import calculate_unified_match_score
            seeker_exp = seeker.resume_data.get("total_experience_years", 0) if isinstance(seeker.resume_data, dict) else 0
            score, _ = calculate_unified_match_score(
                skills=seeker.skills,
                total_exp_years=seeker_exp,
                location=seeker.location,
                entity_id_str=str(seeker.id),
                session=session
            )
            return score
        except Exception:
            pass
    elif session:
        try:
            from api.views.jobs import calculate_unified_match_score
            score, _ = calculate_unified_match_score(
                skills=seeker_skills,
                total_exp_years=0,
                location="",
                entity_id_str=session_id,
                session=session
            )
            return score
        except Exception:
            pass

    flat_seeker = _get_flat_skills(seeker_skills)
    flat_job = _get_flat_skills(job_skills)
    seeker_lower = {s.lower().strip() for s in flat_seeker if s}
    job_lower = {s.lower().strip() for s in flat_job if s}
    
    if seeker_lower and job_lower:
        intersection = seeker_lower & job_lower
        ratio_score = round(len(intersection) / max(1, len(job_lower)) * 100)
        return min(98, ratio_score)

    # No seeker skills or no job skills — return 0 for honest scoring
    if not seeker_lower and job_lower:
        return 0
    if seeker_lower and not job_lower:
        return 0
    return 0


# ── Public (authenticated seeker) endpoints ────────────────────────────────────

CATEGORY_MAP = {
    "engineering": ["engineer", "developer", "frontend", "backend", "full-stack", "fullstack", "devops", "systems architect", "site reliability", "sre", "software engineer", "software developer", "coding"],
    "data & ai": ["data scientist", "data engineer", "data analyst", "machine learning", "ai engineer", "deep learning", "nlp", "business intelligence", "artificial intelligence"],
    "design": ["design", "ui", "ux", "product designer", "figma", "graphic", "user experience", "visual designer"],
    "marketing": ["marketing", "growth", "seo", "content manager", "brand manager", "social media", "copywriter", "campaign manager"],
    "operations": ["operations", "project manager", "product manager", "scrum master", "program manager", "coordinator"],
    "finance": ["finance", "fintech", "accounting", "banking", "crypto", "financial analyst", "tax"],
    "healthcare": ["health", "medical", "pharma", "clinical", "biotech", "nurse", "doctor"],
    "education": ["education", "tutor", "teacher", "academic", "learning instructor", "curriculum"]
}

def get_category_q_filter(category_str):
    category_str = (category_str or "").strip().lower()
    terms = CATEGORY_MAP.get(category_str)
    if not terms:
        for cat_key, keywords in CATEGORY_MAP.items():
            if cat_key in category_str or category_str in cat_key:
                terms = keywords
                break
    from django.db.models import Q
    if terms:
        q_expr = Q()
        for term in terms:
            q_expr |= Q(job_title__icontains=term) | Q(inferred_skills__icontains=term)
        return q_expr
    return Q(job_title__icontains=category_str) | Q(job_description__icontains=category_str) | Q(inferred_skills__icontains=category_str)

@csrf_exempt
@require_seeker_jwt
def list_jobs(request):
    """GET /api/v1/seeker/jobs — list all active public job postings with intelligent search."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        seeker = getattr(request, "seeker", None)
        category = request.GET.get("category", "").strip().lower()
        q = request.GET.get("q", "").strip().lower()
        location = request.GET.get("location", "").strip().lower()
        job_type = request.GET.get("job_type", "").strip().lower()
        try:
            page = max(1, int(request.GET.get("page", 1)))
            per_page = max(1, min(int(request.GET.get("per_page", 10)), 100))
        except ValueError:
            page = 1
            per_page = 10

        from django.db.models import Q, Count
        sessions = Session.objects.filter(status="active").select_related("company").annotate(applicant_count=Count("seeker_applications")).order_by("-created_at")

        search_target = category or q
        if search_target:
            q_filter = get_category_q_filter(search_target)
            sessions = sessions.filter(q_filter)

        if location or job_type:
            norm_jt = job_type.replace("_", "-").replace(" ", "-") if job_type else ""
            filtered_sessions = []
            for s in sessions:
                criteria = s.criteria if isinstance(s.criteria, dict) else {}
                desc_lower = (s.job_description or "").lower()
                title_lower = (s.job_title or "").lower()

                if location:
                    pref_locs = criteria.get("preferred_locations") or []
                    if isinstance(pref_locs, str):
                        pref_locs = [pref_locs]
                    loc_match = any(location in str(loc).lower() for loc in pref_locs if loc)
                    if not loc_match:
                        crit_loc = str(criteria.get("location") or criteria.get("job_location") or "").lower()
                        wp_type = str(criteria.get("workplace_type") or "").lower()
                        work_loc = str(getattr(s, "work_location", None) or "").lower()
                        loc_match = (
                            location in crit_loc
                            or location in wp_type
                            or location in work_loc
                            or location in desc_lower
                            or location in title_lower
                        )
                    if not loc_match:
                        continue

                if norm_jt:
                    crit_emp = str(criteria.get("employment_type") or "").strip().lower()
                    if crit_emp:
                        if norm_jt not in crit_emp.replace("_", "-").replace(" ", "-"):
                            continue
                    else:
                        meta_emp = str(_parse_job_description_meta(s.job_description or "").get("employment_type") or "").strip().lower()
                        if norm_jt not in meta_emp.replace("_", "-").replace(" ", "-") and job_type not in desc_lower:
                            continue

                filtered_sessions.append(s)
                if len(filtered_sessions) >= 200:
                    break
            sessions_to_score = filtered_sessions
        else:
            sessions_to_score = list(sessions[:200])

        # Get seeker's applied session IDs
        applied_ids = set(
            str(sid) for sid in
            JobApplication.objects.filter(seeker=seeker).values_list("session_id", flat=True)
        ) if seeker else set()

        # Get seeker's saved session IDs
        saved_ids = set(
            str(sid) for sid in
            SavedJob.objects.filter(seeker=seeker).values_list("session_id", flat=True)
        ) if seeker else set()

        jobs = []
        seeker_skills = seeker.skills if (seeker and hasattr(seeker, "skills") and seeker.skills) else []

        for s in sessions_to_score:
            score = _compute_match_score(seeker_skills, s.inferred_skills, session_id=str(s.id), seeker=seeker, session=s) if seeker else None
            is_applied = str(s.id) in applied_ids
            is_saved = str(s.id) in saved_ids
            jobs.append(_session_to_job(s, match_score=score, applied=is_applied, is_saved=is_saved))

        # Sort by match score descending
        jobs.sort(key=lambda j: j["match_score"] or 0, reverse=True)

        total_jobs = len(jobs)
        start = (page - 1) * per_page
        end = start + per_page
        paginated_jobs = jobs[start:end]

        return JsonResponse(success_response({
            "jobs": paginated_jobs,
            "total": total_jobs,
            "page": page,
            "per_page": per_page,
            "total_pages": (total_jobs + per_page - 1) // per_page if per_page else 1
        }))
    except Exception as e:
        logger.error("list_jobs error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def job_detail(request, session_id):
    """GET /api/v1/seeker/jobs/<session_id> — single job detail with skill alignment."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        session_uuid = uuid.UUID(str(session_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid job ID format"), status=400)

    try:
        seeker = request.seeker
        session = Session.objects.filter(id=session_uuid, status="active").first()
        if not session:
            return JsonResponse(error_response("Job not found"), status=404)

        score = _compute_match_score(seeker.skills, session.inferred_skills, session_id=str(session.id), seeker=seeker, session=session)
        applied = JobApplication.objects.filter(seeker=seeker, session=session).exists()
        is_saved = SavedJob.objects.filter(seeker=seeker, session=session).exists()

        # Compute skill alignment
        flat_seeker = _get_flat_skills(seeker.skills)
        seeker_lower = {s.lower(): s for s in flat_seeker if s}
        flat_job = _get_flat_skills(session.inferred_skills)
        job_skills = flat_job
        matched_skills = [s for s in job_skills if s.lower() in seeker_lower]
        missing_skills = [s for s in job_skills if s.lower() not in seeker_lower]

        job = _session_to_job(session, match_score=score, applied=applied, is_saved=is_saved)
        job["skill_alignment"] = {
            "matched": matched_skills,
            "missing": missing_skills,
            "match_pct": score,
        }
        return JsonResponse(success_response(job))
    except Exception as e:
        logger.error("job_detail error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def apply_job(request, session_id):
    """
    POST /api/v1/seeker/jobs/<session_id>/apply
    Body: { "cover_note": "..." }  (optional)

    Flow:
      1. Validate seeker has a resume
      2. Check no duplicate application
      3. Create Candidate record in session (for ATS view)
      4. Create JobApplication record
      5. Create Notifications for seeker + company
      6. Send emails (non-blocking)
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    import uuid
    try:
        uuid.UUID(str(session_id))
    except ValueError:
        return JsonResponse(error_response("Invalid job ID format"), status=400)

    try:
        seeker = request.seeker

        if not seeker.resume_data:
            return JsonResponse(error_response("Please upload your resume before applying"), status=400)

        # Enforce free plan limits
        if seeker.tier != "premium":
            from datetime import timedelta
            thirty_days_ago = timezone.now() - timedelta(days=30)
            app_count = JobApplication.objects.filter(seeker=seeker, applied_at__gte=thirty_days_ago).count()
            if app_count >= 3:
                return JsonResponse(error_response("You have reached the limit of 3 job applications per month on the Free Plan. Please upgrade to Premium for unlimited applications."), status=403)

        session = Session.objects.filter(id=session_id, status="active").first()
        if not session:
            return JsonResponse(error_response("Job posting not found or no longer active"), status=404)

        # Duplicate check
        if JobApplication.objects.filter(seeker=seeker, session=session).exists():
            return JsonResponse(error_response("You have already applied to this job"), status=400)

        body = {}
        if request.body:
            try:
                parsed_body = json.loads(request.body)
                if isinstance(parsed_body, dict):
                    body = parsed_body
            except Exception:
                pass
        cover_note = body.get("cover_note", "")

        # Build resume data for Candidate record
        resume = seeker.resume_data or {}

        # Safely convert total_experience_years to float
        raw_exp_years = resume.get("total_experience_years")
        if raw_exp_years is None:
            raw_exp_years = 0.0
        try:
            total_exp = float(raw_exp_years)
        except (ValueError, TypeError):
            total_exp = 0.0

        now = timezone.now()
        raw_phone = seeker.phone or resume.get("phone")
        norm_email = normalize_email(seeker.email)
        norm_phone = normalize_phone(raw_phone)
        company_name = session.company.name if (session.company and session.company.name) else "Between Partner"
        first_round_order = (
            session.rounds[0].get("order", 0)
            if (session.rounds and isinstance(session.rounds[0], dict))
            else 0
        )

        # Phase 3C (G4): atomically persist linked Candidate + JobApplication + initial CandidateStageEvent.
        with transaction.atomic():
            candidate = Candidate.objects.create(
                session=session,
                seeker=seeker,
                name=seeker.full_name,
                email=seeker.email,
                normalized_email=norm_email[:255] if norm_email else None,
                phone=str(raw_phone)[:50] if raw_phone else None,
                normalized_phone=norm_phone[:32] if norm_phone else None,
                location=seeker.location or resume.get("location"),
                resume_file_path=seeker.resume_file_path,
                raw_resume_data=resume,
                normalized_skills=seeker.skills,
                total_experience_years=total_exp,
                status="new",
                pipeline_stage="applied",
                applied_at=now,
                source="platform_apply",
                current_round_index=first_round_order,
            )

            # Calculate match details using jobs module helper (advisory only)
            from api.views.jobs import _calculate_match_score
            _calculate_match_score(candidate, session)

            match_val = _compute_match_score(seeker.skills if seeker.skills else [], [], str(session.id), seeker, session)
            match_score_str = f"{match_val}%" if (match_val is not None and match_val > 0) else "N/A"

            # Phase 3A human-control policy: never auto-reject on resume match_score.
            application = JobApplication.objects.create(
                seeker=seeker,
                session=session,
                candidate=candidate,
                cover_note=cover_note,
                status="applied",
                applied_at=now,
            )

            CandidateStageEvent.objects.create(
                candidate=candidate,
                from_stage="",
                to_stage="applied",
                changed_by="candidate",
                actor_type="candidate",
                reason="Candidate submitted application via job portal",
                created_at=now,
            )

            # Phase 3C (G2): emit ONLY a single neutral submission notification to the seeker.
            Notification.objects.create(
                seeker=seeker,
                type="general",
                title=f"Application Submitted: {session.job_title} at {company_name}",
                message=f"Your application for {session.job_title} at {company_name} has been submitted successfully and is awaiting initial review.",
                link=f"/jobs/applications?app_id={application.id}",
            )

            # Notification for company
            if session.company:
                comp_notif_settings = getattr(session.company, 'notification_settings', {}) or {}
                if comp_notif_settings.get("new_candidate_applied", True):
                    Notification.objects.create(
                        company=session.company,
                        type="application_received",
                        title=f"New Candidate Application: {session.job_title}",
                        message=f"{seeker.full_name} ({match_score_str} Match Score) applied for {session.job_title}.",
                        link=f"/dashboard/sessions/{session_id}",
                    )

        # Send emails with full details (isolated so one failure never suppresses another)
        loc_str = session.criteria.get("location") if (isinstance(session.criteria, dict) and session.criteria.get("location")) else "Remote"
        if session.company and session.company.email:
            try:
                send_application_received_to_company(
                    company_email=session.company.email,
                    company_name=company_name,
                    seeker_name=seeker.full_name,
                    job_title=session.job_title,
                    session_id=session_id,
                    match_score=match_val,
                )
            except Exception as comp_mail_err:
                logger.warning(
                    "Failed to send company application email (app=%s): %s",
                    application.id,
                    type(comp_mail_err).__name__,
                )
            # R2: High-match alert if candidate scores 80%+
            if match_val is not None and match_val >= 80:
                try:
                    send_high_match_alert_to_recruiter(
                        recruiter_email=session.company.email,
                        company_name=company_name,
                        seeker_name=seeker.full_name,
                        job_title=session.job_title,
                        match_score=match_val,
                        session_id=str(session_id),
                        seeker_skills=seeker.skills if seeker.skills else [],
                    )
                except Exception as r2_err:
                    logger.warning(
                        "R2 high-match alert email failed (app=%s): %s",
                        application.id,
                        type(r2_err).__name__,
                    )
        if seeker.email:
            try:
                send_application_confirmation_to_seeker(
                    seeker_email=seeker.email,
                    seeker_name=seeker.full_name,
                    job_title=session.job_title,
                    company_name=company_name,
                    location=loc_str,
                )
            except Exception as seeker_mail_err:
                logger.warning(
                    "Failed to send seeker confirmation email (app=%s): %s",
                    application.id,
                    type(seeker_mail_err).__name__,
                )

        return JsonResponse(success_response({
            "application_id": str(application.id),
            "status": "applied",
            "message": f"Successfully applied to {session.job_title} at {session.company.name if session.company else 'Between Partner'}",
        }), status=201)

    except Exception as e:
        logger.error("apply_job error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


def release_due_results_for_seeker(seeker):
    """
    Phase 3C (G1): Safe no-op. GET endpoints must NEVER mutate JobApplication rows,
    create Notification records, or dispatch emails. Result releases happen exclusively
    through explicit recruiter approval (Phase 3B).
    """
    return 0


@csrf_exempt
@require_seeker_jwt
def my_applications(request):
    """GET /api/v1/seeker/applications — list all seeker's job applications."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        seeker = request.seeker
        apps = list(
            JobApplication.objects.filter(seeker=seeker)
            .select_related("session", "session__company", "candidate")
            .order_by("-applied_at")
        )
        now = timezone.now()

        session_ids = [app.session_id for app in apps if app.session_id]
        candidate_ids = [app.candidate_id for app in apps if app.candidate_id]

        sr_by_session = {}
        if session_ids:
            for sr in SessionRound.objects.filter(session_id__in=session_ids):
                sr_by_session.setdefault(sr.session_id, {})[sr.round_number] = sr

        attempts_by_candidate = {}
        if candidate_ids:
            for att in ApplicantRoundAttempt.objects.filter(candidate_id__in=candidate_ids).select_related("round"):
                attempts_by_candidate.setdefault(att.candidate_id, []).append(att)

        result = []
        for app in apps:
            session = app.session
            candidate = app.candidate
            rounds = session.rounds or []
            sorted_rounds = sorted(
                [r for r in rounds if isinstance(r, dict)],
                key=lambda r: int(r.get("order", 1)),
            )
            attempts = attempts_by_candidate.get(candidate.id, []) if candidate else []
            sr_map = sr_by_session.get(session.id, {})
            result.append(
                serialize_candidate_application(
                    app,
                    session,
                    candidate,
                    attempts,
                    sorted_rounds,
                    now,
                    session_rounds_by_number=sr_map,
                )
            )

        return JsonResponse(success_response({
            "applications": result,
            "total": len(result),
            "server_time": timezone.now().isoformat(),
        }))
    except Exception as e:
        logger.error("my_applications error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def application_detail(request, app_id):
    """GET /api/v1/seeker/applications/<app_id> — single seeker-scoped application detail."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        app_uuid = uuid.UUID(str(app_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid application ID format"), status=400)

    try:
        app = (
            JobApplication.objects.select_related("session", "session__company", "candidate")
            .filter(id=app_uuid, seeker=request.seeker)
            .first()
        )
        if not app:
            return JsonResponse(error_response("Application not found"), status=404)

        session = app.session
        candidate = app.candidate
        rounds = session.rounds or []
        sorted_rounds = sorted(
            [r for r in rounds if isinstance(r, dict)],
            key=lambda r: int(r.get("order", 1)),
        )
        sr_map = {sr.round_number: sr for sr in SessionRound.objects.filter(session=session)}
        attempts = (
            list(ApplicantRoundAttempt.objects.filter(candidate=candidate).select_related("round"))
            if candidate
            else []
        )
        data = serialize_candidate_application(
            app,
            session,
            candidate,
            attempts,
            sorted_rounds,
            timezone.now(),
            session_rounds_by_number=sr_map,
        )
        return JsonResponse(success_response(data))
    except Exception as e:
        logger.error("application_detail error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def application_timeline(request, app_id):
    """GET /api/v1/seeker/applications/<app_id>/timeline — candidate-safe chronological timeline."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        app_uuid = uuid.UUID(str(app_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid application ID format"), status=400)

    try:
        app = (
            JobApplication.objects.select_related("session", "candidate")
            .filter(id=app_uuid, seeker=request.seeker)
            .first()
        )
        if not app:
            return JsonResponse(error_response("Application not found"), status=404)

        attempts = (
            list(ApplicantRoundAttempt.objects.select_related("round").filter(candidate=app.candidate))
            if app.candidate is not None
            else []
        )
        items = build_candidate_timeline(app, app.candidate, attempts, now=timezone.now())
        return JsonResponse(success_response({
            "application_id": str(app.id),
            "items": items,
        }))
    except Exception as e:
        logger.error("application_timeline error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def accept_offer(request, app_id):
    if request.method not in ["POST", "PATCH"]:
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        app_uuid = uuid.UUID(str(app_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid application ID format"), status=400)

    try:
        with transaction.atomic():
            # Lock only job_applications row to avoid PostgreSQL outer-join FOR UPDATE restrictions.
            app = (
                JobApplication.objects.select_for_update()
                .filter(id=app_uuid, seeker=request.seeker)
                .first()
            )
            if not app:
                return JsonResponse(error_response("Application not found"), status=404)

            candidate = app.candidate
            is_eligible = (
                app.status == "hired"
                or (candidate is not None and candidate.pipeline_stage in ("offer", "hired"))
            )
            if not is_eligible:
                return JsonResponse(error_response("You can only accept offers that have been extended"), status=400)

            already_accepted = bool(app.accepted_terms)
            if not already_accepted:
                app.accepted_terms = True
                app.save(update_fields=["accepted_terms"])

            # Phase 3C (G3): NEVER mutate session.status globally on a single candidate's acceptance.
            company_name = app.session.company.name if (app.session and app.session.company) else "Between Partner"

        return JsonResponse(success_response({
            "accepted": True,
            "already_accepted": already_accepted,
            "company_name": company_name,
        }))
    except Exception as e:
        logger.error("accept_offer error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def launch_assessment(request, app_id, round_id):
    """
    POST /api/v1/seeker/applications/<app_id>/rounds/<round_id>/launch
    Mints a short-lived (15 min) portal launch JWT for an active invitation
    without exposing or mutating the stored invitation token hash/sentinel.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        app_uuid = uuid.UUID(str(app_id))
        round_uuid = uuid.UUID(str(round_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid application or round ID format"), status=400)

    try:
        app = (
            JobApplication.objects.select_related("session", "candidate")
            .filter(id=app_uuid, seeker=request.seeker)
            .first()
        )
        if not app or app.candidate is None:
            return JsonResponse(error_response("Application not found"), status=404)

        attempt = (
            ApplicantRoundAttempt.objects.select_related("candidate", "round", "round__session")
            .filter(
                candidate=app.candidate,
                round_id=round_uuid,
                round__session_id=app.session_id,
            )
            .first()
        )
        if not attempt:
            return JsonResponse(error_response("Assessment invitation not found"), status=404)

        if attempt.token_revoked_at is not None:
            return JsonResponse(
                {
                    **error_response("This assessment invitation has been revoked."),
                    "code": "invitation_revoked",
                },
                status=403,
            )

        if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
            return JsonResponse(
                {
                    **error_response("This assessment has already been submitted."),
                    "code": "already_submitted",
                },
                status=409,
            )

        if attempt.token_expires_at is None or attempt.token_expires_at <= timezone.now():
            return JsonResponse(
                {
                    **error_response("This assessment invitation has expired."),
                    "code": "invitation_expired",
                },
                status=410,
            )

        launch_tok, expires_iso = mint_portal_launch_token(attempt, request.seeker)
        return JsonResponse(success_response({
            "token": launch_tok,
            "launch_url": f"/test/entry?token={launch_tok}",
            "round_id": str(attempt.round_id),
            "round_type": attempt.round.round_type,
            "round_name": attempt.round.name,
            "expires_at": expires_iso,
        }))
    except Exception as e:
        logger.error("launch_assessment failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

# ── Notifications ──────────────────────────────────────────────────────────────

@csrf_exempt
@require_seeker_jwt
def get_notifications(request):
    """GET /api/v1/seeker/notifications"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        notifs = Notification.objects.filter(seeker=request.seeker).order_by("-created_at")[:50]
        data = [{
            "id": str(n.id),
            "type": n.type,
            "title": n.title,
            "message": n.message,
            "is_read": n.is_read,
            "link": n.link,
            "created_at": n.created_at.isoformat(),
        } for n in notifs]
        unread_count = Notification.objects.filter(seeker=request.seeker, is_read=False).count()
        return JsonResponse(success_response({"notifications": data, "unread_count": unread_count}))
    except Exception as e:
        logger.error("get_notifications error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def mark_notification_read(request, notif_id):
    """PATCH /api/v1/seeker/notifications/<id>/read"""
    if request.method not in ["PATCH", "POST", "PUT"]:
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        notif_uuid = uuid.UUID(str(notif_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid notification ID format"), status=400)

    try:
        notif = Notification.objects.filter(id=notif_uuid, seeker=request.seeker).first()
        if not notif:
            return JsonResponse(error_response("Notification not found"), status=404)
        notif.is_read = True
        notif.save(update_fields=["is_read"])
        return JsonResponse(success_response({"marked_read": True}))
    except Exception as e:
        logger.error("mark_notification_read error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def mark_all_notifications_read(request):
    """POST /api/v1/seeker/notifications/read-all"""
    if request.method not in ["POST", "PATCH"]:
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        Notification.objects.filter(seeker=request.seeker, is_read=False).update(is_read=True)
        return JsonResponse(success_response({"message": "All notifications marked as read"}))
    except Exception as e:
        logger.error("mark_all_notifications_read error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


# ── Company notifications (for recruiter ATS view) ─────────────────────────────

def get_company_notifications(company, limit=20):
    """Helper used by company dashboard to fetch their notifications."""
    notifs = Notification.objects.filter(company=company).order_by("-created_at")[:limit]
    return [{
        "id": str(n.id),
        "type": n.type,
        "title": n.title,
        "message": n.message,
        "is_read": n.is_read,
        "link": n.link,
        "created_at": n.created_at.isoformat(),
    } for n in notifs]


@csrf_exempt
@require_seeker_jwt
def save_job(request, session_id):
    """
    POST /api/v1/seeker/jobs/<session_id>/save -> Save a job
    DELETE /api/v1/seeker/jobs/<session_id>/save -> Unsave a job
    """
    if request.method not in ["POST", "DELETE"]:
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    try:
        session_uuid = uuid.UUID(str(session_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid job ID format"), status=400)

    try:
        seeker = request.seeker
        try:
            session = Session.objects.get(id=session_uuid)
        except Session.DoesNotExist:
            return JsonResponse(error_response("Job session not found"), status=404)
            
        if request.method == "POST":
            if session.status != "active":
                return JsonResponse(error_response("Job session not found"), status=404)
            saved_job, created = SavedJob.objects.get_or_create(seeker=seeker, session=session)
            return JsonResponse(success_response({"saved": True, "created": created}))
            
        elif request.method == "DELETE":
            SavedJob.objects.filter(seeker=seeker, session=session).delete()
            return JsonResponse(success_response({"saved": False}))
            
    except Exception as e:
        logger.error("save_job error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def get_saved_jobs(request):
    """GET /api/v1/seeker/jobs/saved -> List seeker's saved jobs"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        seeker = request.seeker
        saved_jobs_qs = SavedJob.objects.filter(
            seeker=seeker, session__status="active"
        ).select_related("session", "session__company")
        
        # Get seeker's applied session IDs
        applied_ids = set(
            str(sid) for sid in
            JobApplication.objects.filter(seeker=seeker).values_list("session_id", flat=True)
        )
        
        jobs = []
        for sj in saved_jobs_qs:
            s = sj.session
            score = _compute_match_score(seeker.skills, s.inferred_skills, session_id=str(s.id), seeker=seeker, session=s)
            jobs.append(_session_to_job(s, match_score=score, applied=str(s.id) in applied_ids, is_saved=True))
            
        return JsonResponse(success_response({"jobs": jobs}))
    except Exception as e:
        logger.error("get_saved_jobs error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def generate_cover_letter(request):
    """POST /api/v1/seeker/jobs/generate-cover-letter"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        try:
            data = json.loads(request.body or b"")
        except (json.JSONDecodeError, TypeError, ValueError):
            return JsonResponse(error_response("Invalid JSON body"), status=400)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid JSON body"), status=400)

        raw_title = data.get("job_title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            return JsonResponse(error_response("job_title is required"), status=400)
        job_title = raw_title.strip()

        raw_description = data.get("job_description", "")
        if raw_description is None:
            job_description = ""
        elif isinstance(raw_description, str):
            job_description = raw_description
        else:
            return JsonResponse(error_response("job_description must be a string"), status=400)

        raw_company = data.get("company_name")
        if raw_company is None or (isinstance(raw_company, str) and not raw_company.strip()):
            company_name = "the hiring company"
        elif isinstance(raw_company, str):
            company_name = raw_company.strip()
        else:
            return JsonResponse(error_response("company_name must be a string"), status=400)
            
        seeker = request.seeker
        from agents.cover_letter_agent import CoverLetterGeneratorAgent
        agent = CoverLetterGeneratorAgent()
        
        # Pull candidate details
        seeker_skills = _get_flat_skills(seeker.skills or [])
        resume_data = seeker.resume_data if isinstance(seeker.resume_data, dict) else {}
        seeker_experience = resume_data.get("experience") or resume_data.get("work_experience") or []
        
        letter = agent.generate_cover_letter(
            seeker_name=seeker.full_name,
            seeker_skills=seeker_skills,
            seeker_experience=seeker_experience,
            job_title=job_title,
            job_description=job_description,
            company_name=company_name
        )
        
        return JsonResponse(success_response({"cover_letter": letter}))
    except Exception as e:
        logger.error("generate_cover_letter error (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

