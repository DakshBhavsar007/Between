import os
import uuid
import json
import logging
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from api.models import Session, Candidate, CandidateStageEvent, Company
from workers.celery_worker import _parse_resume_sync, _normalize_skills_sync
from models.schemas import success_response, error_response
from api.views.seeker_jobs import _parse_job_description_meta, _get_salary_range
from api.views.sessions import get_public_jobs_cache_version

from api.services.candidate_pipeline_service import normalize_email, normalize_phone
from api.services.matching_service import calculate_unified_match_score
from api.services.private_documents import sanitize_public_branding_value

logger = logging.getLogger(__name__)


def _calculate_match_score(candidate, session):
    """Calculates and updates candidate match score synchronously against session criteria."""
    entity_id_str = str(candidate.email or candidate.id)
    if hasattr(candidate, "job_applications") and candidate.job_applications.exists():
        app = candidate.job_applications.first()
        if app.seeker_id:
            entity_id_str = str(app.seeker_id)

    score, details = calculate_unified_match_score(
        skills=candidate.normalized_skills,
        total_exp_years=candidate.total_experience_years,
        location=candidate.location,
        entity_id_str=entity_id_str,
        session=session
    )
    candidate.match_score = score
    candidate.recommendation = "Strong" if score >= 75 else ("Moderate" if score >= 50 else "Weak")
    candidate.match_details = details
    candidate.save(update_fields=["match_score", "recommendation", "match_details"])
    # Phase 3A human-control policy: match_score is advisory only — never auto-reject.
    return candidate.match_details

@csrf_exempt
def list_public_jobs(request):
    """
    GET /api/v1/public/jobs
    Lists all active sessions as public job postings.
    Supports query params:
      - query: search in job title / description
      - location: search in preferred locations
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    try:
        query = (request.GET.get("q") or request.GET.get("query") or request.GET.get("category") or "").strip()
        location_filter = request.GET.get("location", "").strip()
        try:
            page = int(request.GET.get("page", 1))
            per_page = int(request.GET.get("per_page", 50))
        except ValueError:
            page = 1
            per_page = 50
        
        # Cap per_page and clamp page to prevent abuse
        page = max(1, page)
        per_page = max(1, min(per_page, 100))

        # Check cache first (versioned cache key so session mutations invalidate cleanly)
        from django.core.cache import cache
        cache_version = get_public_jobs_cache_version()
        cache_key = f"public_jobs:v{cache_version}:{query}:{location_filter}:{page}:{per_page}"
        cached = cache.get(cache_key)
        if cached:
            return JsonResponse(success_response(cached))

        # Only active, non-archived sessions — use DB-level filtering
        qs = Session.objects.filter(status="active").select_related("company").order_by("-created_at")

        if query:
            qs = qs.filter(Q(job_title__icontains=query) | Q(job_description__icontains=query))

        start = (page - 1) * per_page
        end = start + per_page

        if location_filter:
            loc_lower = location_filter.lower()
            matching_sessions = []
            for s in qs:
                criteria = s.criteria if isinstance(s.criteria, dict) else {}
                preferred_locations = criteria.get("preferred_locations") or []
                if isinstance(preferred_locations, str):
                    preferred_locations = [preferred_locations]
                loc_match = any(
                    loc_lower in str(loc).lower()
                    for loc in preferred_locations
                    if loc
                )
                if not loc_match:
                    crit_loc = str(criteria.get("location") or criteria.get("job_location") or "").lower()
                    work_loc = str(getattr(s, "work_location", None) or "").lower()
                    if loc_lower in crit_loc or loc_lower in work_loc:
                        loc_match = True
                if not loc_match and loc_lower in (s.job_description or "").lower():
                    loc_match = True
                if loc_match:
                    matching_sessions.append(s)
            total_jobs = len(matching_sessions)
            paginated_sessions = matching_sessions[start:end]
        else:
            total_jobs = qs.count()
            paginated_sessions = list(qs[start:end])

        jobs = []
        for s in paginated_sessions:
            criteria = s.criteria if isinstance(s.criteria, dict) else {}
            preferred_locations = criteria.get("preferred_locations", [])
            company_name = s.company.name if s.company else "Between Partner"
            meta = _parse_job_description_meta(s.job_description)

            jobs.append({
                "id": str(s.id),
                "job_title": s.job_title,
                "job_description": s.job_description,
                "company_name": company_name,
                "company_logo_path": (
                    sanitize_public_branding_value(s.company.logo_path, "companies") or None
                    if s.company
                    else None
                ),
                "required_skills": criteria.get("required_skills", []),
                "nice_to_have": criteria.get("nice_to_have", []),
                "preferred_locations": preferred_locations,
                "min_experience": criteria.get("min_experience", 0),
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "salary_range": _get_salary_range(s),
                "location": meta["location"],
                "employment_type": criteria.get("employment_type") or meta["employment_type"],
                "workplace_type": criteria.get("workplace_type") or None
            })
        
        response_data = {
            "jobs": jobs,
            "total": total_jobs,
            "page": page,
            "per_page": per_page,
            "total_pages": (total_jobs + per_page - 1) // per_page if per_page else 1
        }
        
        # Cache for 5 minutes
        cache.set(cache_key, response_data, 300)
        
        return JsonResponse(success_response(response_data))
    except Exception as e:
        logger.error("list_public_jobs failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
def get_public_job(request, session_id):
    """
    GET /api/v1/public/jobs/<session_id>
    Gets full description and criteria for a specific job session.
    """
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    try:
        try:
            uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            return JsonResponse(error_response("Invalid job ID format"), status=400)
            
        s = Session.objects.filter(id=session_id, status="active").select_related("company").first()
        if not s:
            return JsonResponse(error_response("Job posting not found"), status=404)
            
        criteria = s.criteria if isinstance(s.criteria, dict) else {}
        company_name = s.company.name if s.company else "Between Partner"
        meta = _parse_job_description_meta(s.job_description)
        
        return JsonResponse(success_response({
            "id": str(s.id),
            "job_title": s.job_title,
            "job_description": s.job_description,
            "full_description": s.job_description,
            "company_id": str(s.company.id) if s.company else None,
            "company_name": company_name,
            "company_logo_path": (
                sanitize_public_branding_value(s.company.logo_path, "companies") or None
                if s.company
                else None
            ),
            "inferred_skills": s.inferred_skills or [],
            "required_skills": criteria.get("required_skills", []),
            "nice_to_have": criteria.get("nice_to_have", []),
            "preferred_locations": criteria.get("preferred_locations", []),
            "min_experience": criteria.get("min_experience", 0),
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "salary_range": _get_salary_range(s),
            "location": meta["location"],
            "employment_type": criteria.get("employment_type") or meta["employment_type"],
            "workplace_type": criteria.get("workplace_type") or None
        }))
    except Exception as e:
        logger.error("get_public_job failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
def apply_public_job(request, session_id):
    """
    POST /api/v1/public/jobs/<session_id>/apply
    Applies for a job by uploading a resume. Parses it, creates a candidate,
    calculates the matching details, and returns them to the seeker.
    Also handles pure parsing if session_id is "parse-only".
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
        
    abs_temp_path = None
    try:
        is_parse_only = (session_id == "parse-only")
        session = None
        
        if not is_parse_only:
            try:
                uuid.UUID(session_id)
            except (ValueError, TypeError, AttributeError):
                return JsonResponse(error_response("Invalid job ID format"), status=400)
                
            session = Session.objects.filter(id=session_id, status="active").first()
            if not session:
                return JsonResponse(error_response("Job posting not found"), status=404)
                
        resume_file = request.FILES.get("file")
        if not resume_file:
            return JsonResponse(error_response("Resume file is required"), status=400)
            
        # Optional metadata fields from frontend
        seeker_name = request.POST.get("name")
        seeker_email = (request.POST.get("email") or "").strip() or None
        seeker_phone = (request.POST.get("phone") or "").strip() or None

        # Early duplicate check if explicit email supplied
        if not is_parse_only and seeker_email:
            early_norm_email = normalize_email(seeker_email)
            if early_norm_email and Candidate.objects.filter(
                session=session,
                deleted_at__isnull=True,
            ).filter(
                Q(normalized_email=early_norm_email) | Q(email__iexact=early_norm_email)
            ).exists():
                return JsonResponse(
                    error_response("An application with this email already exists for this job."),
                    status=409,
                )
        
        # Save uploaded file to local temp
        temp_dir = os.path.join("uploads", "temp_job_seeker")
        os.makedirs(temp_dir, exist_ok=True)
        file_uuid = uuid.uuid4()
        file_ext = os.path.splitext(resume_file.name)[1]
        temp_file_name = f"{file_uuid}{file_ext}"
        temp_file_path = os.path.join(temp_dir, temp_file_name)
        
        path = default_storage.save(temp_file_path, ContentFile(resume_file.read()))
        abs_temp_path = default_storage.path(path)
        
        # Synchronously parse the resume
        parsed_res = _parse_resume_sync(abs_temp_path, skip_llm=False)
        raw_data = parsed_res.get("parsed", {})
        
        # Normalize skills
        raw_skills = raw_data.get("skills", [])
        normalized_skills = _normalize_skills_sync(raw_skills)

        final_email = (seeker_email or raw_data.get("email") or "").strip() or None
        final_phone = (seeker_phone or raw_data.get("phone") or "").strip() or None
        norm_email = normalize_email(final_email)
        norm_phone = normalize_phone(final_phone)
        
        response_data = {
            "parsed_profile": {
                "name": seeker_name or raw_data.get("name") or resume_file.name.split(".")[0],
                "email": final_email,
                "phone": final_phone,
                "location": raw_data.get("location") or "Unknown",
                "linkedin_url": raw_data.get("linkedin_url"),
                "github_url": raw_data.get("github_url"),
                "total_experience_years": float(raw_data.get("total_experience_years") or 0.0),
                "skills": normalized_skills,
                "experience": raw_data.get("experience", []),
                "education": raw_data.get("education", [])
            }
        }
        
        if not is_parse_only:
            # Create Candidate in database under the Job Session
            rounds = session.rounds or []
            first_round_order = rounds[0]["order"] if rounds else 0
            now = timezone.now()
            safe_resume_name = os.path.basename(str(resume_file.name or "resume").replace("\\", "/")).strip() or "resume"
            abs_permanent_path = None

            with transaction.atomic():
                locked_session = Session.objects.select_for_update().get(id=session.id)
                if norm_email and Candidate.objects.filter(
                    session=locked_session,
                    deleted_at__isnull=True,
                ).filter(
                    Q(normalized_email=norm_email) | Q(email__iexact=norm_email)
                ).exists():
                    return JsonResponse(
                        error_response("An application with this email already exists for this job."),
                        status=409,
                    )

                # Save file permanently under the session upload folder
                permanent_dir = os.path.join("uploads", str(session.id))
                os.makedirs(permanent_dir, exist_ok=True)
                permanent_file_name = f"{uuid.uuid4()}_{safe_resume_name}"
                permanent_path = os.path.join(permanent_dir, permanent_file_name)

                # Copy file
                with open(abs_temp_path, "rb") as f_src:
                    file_content = f_src.read()
                    path_perm = default_storage.save(permanent_path, ContentFile(file_content))
                    abs_permanent_path = default_storage.path(path_perm)

                try:
                    candidate = Candidate.objects.create(
                        session=locked_session,
                        name=response_data["parsed_profile"]["name"],
                        email=norm_email or final_email,
                        normalized_email=norm_email[:255] if norm_email else None,
                        phone=final_phone[:50] if final_phone else None,
                        normalized_phone=norm_phone[:32] if norm_phone else None,
                        location=response_data["parsed_profile"]["location"],
                        total_experience_years=response_data["parsed_profile"]["total_experience_years"],
                        normalized_skills=normalized_skills,
                        raw_resume_data=parsed_res,
                        resume_file_path=abs_permanent_path,
                        current_round_index=first_round_order,
                        status="new",
                        pipeline_stage="applied",
                        applied_at=now,
                        source="public_apply"
                    )

                    CandidateStageEvent.objects.create(
                        candidate=candidate,
                        from_stage="",
                        to_stage="applied",
                        changed_by="candidate",
                        actor_type="candidate",
                        reason="Candidate submitted application via public job link",
                        created_at=now,
                    )

                    # Calculate advisory match details (never auto-rejects)
                    match_details = _calculate_match_score(candidate, locked_session)
                except Exception:
                    if abs_permanent_path and os.path.exists(abs_permanent_path):
                        try:
                            os.remove(abs_permanent_path)
                        except Exception:
                            pass
                    raise

            response_data["match_details"] = match_details
            response_data["candidate_id"] = str(candidate.id)
            
        return JsonResponse(success_response(response_data))
    except Exception as e:
        logger.error("apply_public_job failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
    finally:
        if abs_temp_path and os.path.exists(abs_temp_path):
            try:
                os.remove(abs_temp_path)
            except Exception:
                pass

