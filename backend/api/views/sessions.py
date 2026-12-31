import json
import uuid
import logging
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Count
from django.utils import timezone
from asgiref.sync import async_to_sync

from api.models import Company, Session, Candidate, IngestJob
from api.decorators import require_api_key, check_rate_limit
from models.schemas import success_response, error_response
from agents.inference_agent import SkillInferenceAgent
from workers.celery_worker import match_all_candidates

logger = logging.getLogger(__name__)

ALLOWED_SESSION_STATUSES = {"draft", "active", "closed", "completed", "archived", "analysis"}
PUBLIC_JOBS_CACHE_VERSION_KEY = "public_jobs_cache_version"


def get_public_jobs_cache_version() -> int:
    """Return the current public jobs cache version for versioned cache keys."""
    from django.core.cache import cache
    try:
        version = cache.get(PUBLIC_JOBS_CACHE_VERSION_KEY)
        if version is None:
            cache.add(PUBLIC_JOBS_CACHE_VERSION_KEY, 1, timeout=None)
            version = cache.get(PUBLIC_JOBS_CACHE_VERSION_KEY, 1)
        return int(version)
    except Exception:
        return 1


def invalidate_public_jobs_cache() -> int:
    """Bump the public jobs cache version so LocMemCache and Redis entries invalidate cleanly."""
    from django.core.cache import cache
    try:
        cache.add(PUBLIC_JOBS_CACHE_VERSION_KEY, 1, timeout=None)
        return int(cache.incr(PUBLIC_JOBS_CACHE_VERSION_KEY))
    except (ValueError, TypeError):
        try:
            cache.set(PUBLIC_JOBS_CACHE_VERSION_KEY, 2, timeout=None)
            return 2
        except Exception as inner_err:
            logger.warning("Failed to reset public jobs cache version (%s)", type(inner_err).__name__)
            return 1
    except Exception as cache_err:
        logger.warning("Failed to invalidate public jobs cache (%s)", type(cache_err).__name__)
        return 1


def serialize_session_summary(session, status_counts=None):
    """Serialize a Session summary payload for list endpoints."""
    counts = status_counts if isinstance(status_counts, dict) else {}
    return {
        "id": str(session.id),
        "name": session.name,
        "job_title": session.job_title,
        "status": session.status,
        "rounds": session.rounds,
        "candidate_counts": counts,
        "total_candidates": sum(counts.values()),
        "hired": counts.get("hired", 0),
        "rejected": counts.get("rejected", 0),
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.updated_at.isoformat() if session.updated_at else None,
    }


def apply_session_update_fields(session, data):
    """Apply validated scalar and criteria metadata updates to a Session instance.
    Returns (changed_fields, error_message_or_none). Does not save or enforce tier limits.
    """
    changed = []
    if "name" in data and data["name"] is not None:
        session.name = data["name"]
        changed.append("name")
    if "job_title" in data and data["job_title"] is not None:
        session.job_title = data["job_title"]
        changed.append("job_title")
    if "job_description" in data and data["job_description"] is not None:
        session.job_description = data["job_description"]
        changed.append("job_description")
    if "min_salary" in data or "salary_min" in data:
        session.min_salary = data.get("min_salary") if "min_salary" in data else data.get("salary_min")
        changed.append("min_salary")
    if "max_salary" in data or "salary_max" in data:
        session.max_salary = data.get("max_salary") if "max_salary" in data else data.get("salary_max")
        changed.append("max_salary")
    if "salary_currency" in data and data["salary_currency"] is not None:
        session.salary_currency = data["salary_currency"]
        changed.append("salary_currency")
    if "employment_type" in data or "workplace_type" in data:
        criteria = dict(session.criteria) if isinstance(session.criteria, dict) else {}
        criteria_changed = False
        if "employment_type" in data and data["employment_type"] is not None:
            emp_val = str(data["employment_type"]).strip()
            if emp_val:
                criteria["employment_type"] = emp_val
                criteria_changed = True
        if "workplace_type" in data and data["workplace_type"] is not None:
            wp_val = str(data["workplace_type"]).strip()
            if wp_val:
                criteria["workplace_type"] = wp_val
                criteria_changed = True
        if criteria_changed:
            session.criteria = criteria
            changed.append("criteria")
    if "status" in data and data["status"] is not None:
        requested_status = str(data["status"]).strip().lower() if isinstance(data["status"], str) else ""
        if requested_status not in ALLOWED_SESSION_STATUSES:
            return changed, f"Invalid status. Allowed values: {', '.join(sorted(ALLOWED_SESSION_STATUSES))}"
        session.status = requested_status
        changed.append("status")
    return changed, None


def _is_valid_uuid(val):
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _parse_json_object(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None

def _verify_session_ownership(session, company):
    if str(session.company_id) != str(company.id):
        raise PermissionError("Access denied")

def _get_effective_company_tier(company):
    """
    Returns the company's active plan tier ('free', 'business', 'enterprise').
    Checks CompanyBillingSubscription first (if active and not expired),
    syncs company.tier, and returns the effective tier string.
    """
    try:
        from api.models import CompanyBillingSubscription
        sub = CompanyBillingSubscription.objects.filter(company_id=company.id).first()
        if sub:
            from django.utils import timezone
            now = timezone.now()
            is_active = (sub.status == "active")
            if sub.current_period_end:
                sub_end = sub.current_period_end if sub.current_period_end.tzinfo else timezone.make_aware(sub.current_period_end)
                if now >= sub_end:
                    is_active = False

            if is_active and sub.plan:
                plan_tier = sub.plan.lower()
                if (company.tier or "").lower() != plan_tier:
                    company.tier = plan_tier
                    company.save(update_fields=["tier"])
                return plan_tier
    except Exception:
        pass

    return (company.tier or "free").lower()

@csrf_exempt
@require_api_key
def session_root(request):
    """Handles GET /api/v1/sessions/ (list) and POST /api/v1/sessions/ (create)"""
    if request.method == "POST":
        try:
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp
            name = data.get("name")
            job_title = data.get("job_title")
            job_description = data.get("job_description")
            if not name or not job_title or not job_description:
                return JsonResponse(error_response("name, job_title, job_description are required"), status=400)

            rounds_req = data.get("rounds") or []
            rounds_data = []
            for r in rounds_req:
                ann_date = r.get("result_announcement_date")
                rounds_data.append({
                    "name": r.get("name"),
                    "interviewer": r.get("interviewer"),
                    "order": r.get("order"),
                    "result_announcement_date": ann_date if ann_date else None,
                    "round_type": r.get("round_type"),
                    "interview_mode": r.get("interview_mode"),
                    "passing_score": r.get("passing_score", 50)
                })

            if job_title == "Smart Analyzer Session":
                status_val = "analysis"
            else:
                raw_status = data.get("status")
                if raw_status is None or raw_status == "":
                    requested_status = "active"
                elif isinstance(raw_status, str):
                    requested_status = raw_status.strip().lower()
                else:
                    return JsonResponse(
                        error_response(f"Invalid status. Allowed values: {', '.join(sorted(ALLOWED_SESSION_STATUSES))}"),
                        status=400,
                    )
                if requested_status not in ALLOWED_SESSION_STATUSES:
                    return JsonResponse(
                        error_response(f"Invalid status. Allowed values: {', '.join(sorted(ALLOWED_SESSION_STATUSES))}"),
                        status=400,
                    )
                if requested_status not in ("active", "draft"):
                    return JsonResponse(
                        error_response("New sessions can only be created with status 'active' or 'draft'"),
                        status=400,
                    )
                status_val = requested_status

            if status_val == "active":
                active_count = Session.objects.filter(company=request.company, status="active").count()
                company_tier = _get_effective_company_tier(request.company)
                if company_tier == "free" and active_count >= 1:
                    return JsonResponse(error_response("Starter (Free) plan is limited to 1 active session. Please upgrade your plan for more active sessions."), status=403)
                elif company_tier == "business" and active_count >= 5:
                    return JsonResponse(error_response("Business plan is limited to 5 active sessions. Please upgrade to Enterprise plan for unlimited sessions."), status=403)

            initial_criteria = dict(data["criteria"]) if isinstance(data.get("criteria"), dict) else {}
            if data.get("employment_type") is not None:
                emp_val = str(data["employment_type"]).strip()
                if emp_val:
                    initial_criteria["employment_type"] = emp_val
            if data.get("workplace_type") is not None:
                wp_val = str(data["workplace_type"]).strip()
                if wp_val:
                    initial_criteria["workplace_type"] = wp_val

            new_session = Session.objects.create(
                company=request.company,
                name=name,
                job_title=job_title,
                job_description=job_description,
                rounds=rounds_data,
                criteria=initial_criteria,
                status=status_val,
                min_salary=data.get("min_salary") if data.get("min_salary") is not None else data.get("salary_min"),
                max_salary=data.get("max_salary") if data.get("max_salary") is not None else data.get("salary_max"),
                salary_currency=data.get("salary_currency", "INR")
            )
            invalidate_public_jobs_cache()

            # Trigger in-app & email notifications for company followers
            if status_val == "active" and job_title != "Smart Analyzer Session":
                try:
                    from api.services.notification_service import notify_followers_of_new_job
                    notify_followers_of_new_job(new_session)
                except Exception as notify_err:
                    logger.warning("Failed to notify followers of new job (%s)", type(notify_err).__name__)

            return JsonResponse(success_response({
                "id": str(new_session.id),
                "name": new_session.name,
                "job_title": new_session.job_title,
                "job_description": new_session.job_description,
                "rounds": new_session.rounds,
                "criteria": new_session.criteria,
                "status": new_session.status,
                "created_at": new_session.created_at.isoformat() if new_session.created_at else None
            }))
        except Exception as e:
            logger.error("session_root POST failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)

    elif request.method == "GET":
        try:
            status = request.GET.get("status")
            try:
                page = int(request.GET.get("page", 1))
                per_page = int(request.GET.get("per_page", 20))
            except (ValueError, TypeError):
                return JsonResponse(error_response("Invalid pagination parameters"), status=400)

            qs = Session.objects.filter(company_id=request.company.id)
            if status:
                qs = qs.filter(status=status)
            else:
                qs = qs.exclude(status="analysis")

            qs = qs.order_by("-created_at")
            
            # Pagination
            offset = (page - 1) * per_page
            sessions = qs[offset:offset+per_page]

            # Optimize candidate count N+1 query:
            session_ids = [s.id for s in sessions]
            candidate_counts_qs = Candidate.objects.filter(session_id__in=session_ids) \
                                                   .values('session_id', 'status') \
                                                   .annotate(count=Count('id'))
            
            # Group by session ID in Python
            counts_by_session = {}
            for item in candidate_counts_qs:
                sid = str(item['session_id'])
                c_status = item['status']
                c_count = item['count']
                counts_by_session.setdefault(sid, {})[c_status] = c_count

            result = [
                serialize_session_summary(s, counts_by_session.get(str(s.id), {}))
                for s in sessions
            ]

            return JsonResponse(success_response(result))
        except Exception as e:
            logger.error("session_root GET failed (%s)", type(e).__name__)
            return JsonResponse(error_response("An internal error occurred."), status=500)
    else:
        return JsonResponse(error_response("Method not allowed"), status=405)

@csrf_exempt
@require_api_key
def session_detail(request, session_id):
    """Handles GET, PATCH, DELETE /api/v1/sessions/{session_id}"""
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        try:
            _verify_session_ownership(session, request.company)
        except PermissionError:
            return JsonResponse(error_response("Access denied"), status=403)

        if request.method == "GET":
            # Count candidates per round (excluding hired/rejected)
            round_counts_qs = Candidate.objects.filter(
                session_id=session.id
            ).exclude(
                status__in=["hired", "rejected"]
            ).values('current_round_index').annotate(count=Count('id'))
            round_counts = {str(item['current_round_index']): item['count'] for item in round_counts_qs}

            # Merge legacy round_index=0 into the first round
            if "0" in round_counts and session.rounds:
                first_order = str(session.rounds[0].get("order", 1))
                round_counts[first_order] = round_counts.get(first_order, 0) + round_counts.pop("0")

            total_hired = Candidate.objects.filter(session_id=session.id, status="hired").count()
            total_rejected = Candidate.objects.filter(session_id=session.id, status="rejected").count()

            return JsonResponse(success_response({
                "id": str(session.id),
                "name": session.name,
                "job_title": session.job_title,
                "job_description": session.job_description,
                "rounds": session.rounds,
                "criteria": session.criteria,
                "inferred_skills": session.inferred_skills,
                "status": session.status,
                "min_salary": session.min_salary,
                "max_salary": session.max_salary,
                "salary_currency": session.salary_currency,
                "current_round": session.current_round_index,
                "candidate_counts_per_round": round_counts,
                "total_hired": total_hired,
                "total_rejected": total_rejected,
                "gmail_address": session.gmail_address,
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "updated_at": session.updated_at.isoformat() if session.updated_at else None
            }))

        elif request.method == "PATCH":
            data, err_resp = _parse_json_object(request)
            if err_resp is not None:
                return err_resp

            # Validate status transition and tier limits BEFORE mutating rounds or fields
            became_active = False
            if "status" in data and data["status"] is not None:
                requested_status = str(data["status"]).strip().lower() if isinstance(data["status"], str) else ""
                if requested_status not in ALLOWED_SESSION_STATUSES:
                    return JsonResponse(
                        error_response(f"Invalid status. Allowed values: {', '.join(sorted(ALLOWED_SESSION_STATUSES))}"),
                        status=400,
                    )
                if requested_status == "active" and session.status != "active":
                    active_count = Session.objects.filter(company=request.company, status="active").count()
                    company_tier = _get_effective_company_tier(request.company)
                    if company_tier == "free" and active_count >= 1:
                        return JsonResponse(error_response("Starter (Free) plan is limited to 1 active session. Please upgrade your plan to activate more sessions."), status=403)
                    elif company_tier == "business" and active_count >= 5:
                        return JsonResponse(error_response("Business plan is limited to 5 active sessions. Please upgrade to Enterprise plan to activate more sessions."), status=403)
                    became_active = True

            _, update_err = apply_session_update_fields(session, data)
            if update_err:
                return JsonResponse(error_response(update_err), status=400)

            if "rounds" in data and data["rounds"] is not None:
                rounds_data = []
                for r in data["rounds"]:
                    ann_date = r.get("result_announcement_date")
                    rounds_data.append({
                        "name": r.get("name"),
                        "interviewer": r.get("interviewer"),
                        "order": r.get("order"),
                        "result_announcement_date": ann_date if ann_date else None,
                        "round_type": r.get("round_type"),
                        "interview_mode": r.get("interview_mode"),
                        "passing_score": r.get("passing_score", 50)
                    })

                from django.db import transaction
                from api.models import SessionRound
                from api.services.assessment_invitation_service import session_has_dependent_round_records

                def _infer_round_type(r_cfg):
                    rtype = r_cfg.get("round_type")
                    if not rtype:
                        name_lower = (r_cfg.get("name") or "").lower()
                        if "aptitude" in name_lower or "mcq" in name_lower:
                            rtype = "mcq"
                        elif "coding" in name_lower or "programming" in name_lower:
                            rtype = "coding"
                        else:
                            rtype = "interview"
                    return rtype

                with transaction.atomic():
                    locked_session = Session.objects.select_for_update().get(id=session.id)
                    existing_rounds = list(SessionRound.objects.filter(session=locked_session).order_by("round_number"))
                    dep_counts = session_has_dependent_round_records(locked_session)

                    incoming_specs = []
                    for idx, r in enumerate(rounds_data):
                        round_num = int(r.get("order")) if r.get("order") is not None else (idx + 1)
                        incoming_specs.append((round_num, _infer_round_type(r), r))

                    if dep_counts:
                        existing_sig = {sr.round_number: sr.round_type for sr in existing_rounds}
                        incoming_sig = {rn: rt for rn, rt, _r in incoming_specs}
                        if incoming_sig != existing_sig or len(incoming_specs) != len(existing_rounds):
                            return JsonResponse(
                                {
                                    **error_response(
                                        "Cannot add, remove, reorder, or change the type of rounds because "
                                        "existing invitations, attempts, submissions, or proctoring records "
                                        "depend on them. You may safely edit round metadata (name, announcement date, "
                                        "passing score, interviewer) without deleting history, or create a new session."
                                    ),
                                    "code": "destructive_round_replacement_blocked",
                                    "dependent_records": dep_counts,
                                },
                                status=409,
                            )

                        # Safe in-place metadata update only — never delete or recreate SessionRound rows.
                        sr_by_num = {sr.round_number: sr for sr in existing_rounds}
                        for rn, _rt, r in incoming_specs:
                            sr = sr_by_num[rn]
                            update_fields = []
                            new_name = r.get("name")
                            if new_name is not None and new_name != sr.name:
                                sr.name = new_name
                                update_fields.append("name")
                            new_passing = r.get("passing_score")
                            if new_passing is not None and int(new_passing) != sr.passing_score:
                                sr.passing_score = int(new_passing)
                                update_fields.append("passing_score")
                            if update_fields:
                                sr.save(update_fields=update_fields)
                    else:
                        # No dependent records exist — safe to rebuild rounds during initial setup.
                        SessionRound.objects.filter(session=locked_session).delete()
                        for rn, rtype, r in incoming_specs:
                            time_limit = 20 if rtype == "mcq" else (45 if rtype == "coding" else 25)
                            coding_problems = (
                                [
                                    {"slug": "two-sum", "difficulty": "easy"},
                                    {"slug": "valid-parentheses", "difficulty": "easy"},
                                ]
                                if rtype == "coding"
                                else []
                            )
                            SessionRound.objects.create(
                                session=locked_session,
                                round_type=rtype,
                                round_number=rn,
                                name=r.get("name") or f"Round {rn}",
                                time_limit_minutes=time_limit,
                                mcq_question_count=20 if rtype == "mcq" else 0,
                                coding_problems=coding_problems,
                                passing_score=int(r.get("passing_score", 50)),
                            )

                    session.rounds = rounds_data

                # Phase 3A.1: Do NOT eagerly create hashed ApplicantRoundAttempt rows here.

            session.updated_at = timezone.now()
            session.save()
            invalidate_public_jobs_cache()

            if became_active and session.job_title != "Smart Analyzer Session":
                try:
                    from api.services.notification_service import notify_followers_of_new_job
                    notify_followers_of_new_job(session)
                except Exception as notify_err:
                    logger.warning("Failed to notify followers on job activation (%s)", type(notify_err).__name__)

            return JsonResponse(success_response({
                "message": "Session updated",
                "id": str(session.id),
                "name": session.name,
                "status": session.status,
                "updated_at": session.updated_at.isoformat()
            }))

        elif request.method == "DELETE":
            # Check delete_candidates or hard_delete flag
            data = {}
            if request.body:
                try:
                    data = json.loads(request.body)
                except ValueError:
                    pass

            hard_delete = data.get("hard_delete", False) or request.GET.get("hard", "false").lower() == "true" or request.GET.get("hard_delete", "false").lower() == "true"
            delete_candidates = data.get("delete_candidates", False)

            if hard_delete:
                session.delete()
                invalidate_public_jobs_cache()
                return JsonResponse(success_response({"message": "Session deleted"}))

            if delete_candidates:
                Candidate.objects.filter(session_id=session.id).delete()

            session.status = "archived"
            session.save(update_fields=['status'])
            invalidate_public_jobs_cache()

            return JsonResponse(success_response({"message": "Session archived"}))

        else:
            return JsonResponse(error_response("Method not allowed"), status=405)
    except Exception as e:
        logger.error("session_detail failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def set_criteria(request, session_id):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        try:
            _verify_session_ownership(session, request.company)
        except PermissionError:
            return JsonResponse(error_response("Access denied"), status=403)

        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        weights = data.get("weights", {"skills": 0.5, "experience": 0.3, "location": 0.2})
        if weights:
            total = sum(weights.values())
            if not 0.98 <= total <= 1.02:
                return JsonResponse(error_response(f"Weights must sum to 1.0, got {total:.2f}"), status=400)

        criteria = dict(session.criteria) if isinstance(session.criteria, dict) else {}
        criteria.update({
            "required_skills": data.get("required_skills", criteria.get("required_skills", [])),
            "nice_to_have": data.get("nice_to_have", criteria.get("nice_to_have", [])),
            "preferred_locations": data.get("preferred_locations", criteria.get("preferred_locations", [])),
            "min_experience": data.get("min_experience", criteria.get("min_experience", 0)),
            "min_match_score": data.get("min_match_score", criteria.get("min_match_score", 0)),
            "weights": weights,
            "salary_min": data["salary_min"] if "salary_min" in data else criteria.get("salary_min"),
            "salary_max": data["salary_max"] if "salary_max" in data else criteria.get("salary_max"),
            "salary_currency": data.get("salary_currency") or criteria.get("salary_currency") or "INR",
        })
        if "employment_type" in data and data["employment_type"] is not None:
            emp_val = str(data["employment_type"]).strip()
            if emp_val:
                criteria["employment_type"] = emp_val
        if "workplace_type" in data and data["workplace_type"] is not None:
            wp_val = str(data["workplace_type"]).strip()
            if wp_val:
                criteria["workplace_type"] = wp_val
        session.criteria = criteria
        if "salary_min" in data or "min_salary" in data:
            session.min_salary = data["salary_min"] if "salary_min" in data else data["min_salary"]
        if "salary_max" in data or "max_salary" in data:
            session.max_salary = data["salary_max"] if "salary_max" in data else data["max_salary"]
        if "salary_currency" in data and data["salary_currency"]:
            session.salary_currency = data["salary_currency"]
        session.updated_at = timezone.now()
        session.save()
        invalidate_public_jobs_cache()

        candidate_count = Candidate.objects.filter(session_id=session.id).count()
        if candidate_count > 0:
            job = IngestJob.objects.create(
                session=session,
                type="match_all",
                status="pending",
                total_files=candidate_count
            )

            match_all_candidates.delay(str(session.id), str(job.id))

            return JsonResponse(success_response({
                "updated": True,
                "criteria": criteria,
                "rematching": True,
                "job_id": str(job.id)
            }))

        return JsonResponse(success_response({"updated": True, "criteria": criteria}))
    except Exception as e:
        logger.error("set_criteria failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def infer_skills(request, session_id):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        try:
            _verify_session_ownership(session, request.company)
        except PermissionError:
            return JsonResponse(error_response("Access denied"), status=403)

        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        job_description = data.get("job_description")
        if not job_description:
            return JsonResponse(error_response("job_description is required"), status=400)

        agent = SkillInferenceAgent()
        # Call the async agent function in a synchronous context using async_to_sync
        result = async_to_sync(agent.infer_from_jd)(job_description)

        session.inferred_skills = result
        session.updated_at = timezone.now()
        session.save()

        return JsonResponse(success_response(result))
    except Exception as e:
        logger.error("infer_skills failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
@check_rate_limit("match")
def trigger_match_all(request, session_id):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        try:
            _verify_session_ownership(session, request.company)
        except PermissionError:
            return JsonResponse(error_response("Access denied"), status=403)

        job = IngestJob.objects.create(
            session=session,
            type="match_all",
            status="pending"
        )

        match_all_candidates.delay(str(session.id), str(job.id))

        return JsonResponse(success_response({"job_id": str(job.id), "status": "pending"}))
    except Exception as e:
        logger.error("trigger_match_all failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_api_key
def generate_jd(request):
    """POST /api/v1/sessions/generate-jd"""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        job_title = data.get("job_title")
        skills = data.get("skills", [])
        experience_years = data.get("experience_years", 3)
        company_name = request.company.name if request.company else "Our Company"
        
        if not job_title:
            return JsonResponse(error_response("job_title is required"), status=400)
            
        from agents.jd_generator_agent import JobDescriptionGeneratorAgent
        agent = JobDescriptionGeneratorAgent()
        jd_text = agent.generate_jd(job_title, skills, experience_years, company_name)
        
        return JsonResponse(success_response({"job_description": jd_text}))
    except Exception as e:
        logger.error("generate_jd failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

