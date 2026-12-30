import json
import logging
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.decorators import rate_limit_ip, require_recruiter_jwt
from api.views.seeker_auth import require_seeker_jwt
from models.schemas import success_response, error_response
from api.models import Session

from agents.salary_prediction_agent import SalaryPredictionAgent
from agents.job_recommendation_agent import JobRecommendationAgent
from agents.resume_quality_agent import ResumeQualityAgent
from agents.normalization_agent import SkillNormalizationAgent

logger = logging.getLogger(__name__)


def _parse_json_dict(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None


@csrf_exempt
@require_seeker_jwt
def predict_salary_view(request):
    """POST /api/v1/seeker/predict-salary - predicts predicted salary range."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_dict(request)
        if err_resp is not None:
            return err_resp
        skills = data.get("skills", [])
        experience = float(data.get("experience_years", 0.0))
        location = data.get("location", "Remote")
        currency = data.get("currency", "USD")

        agent = SalaryPredictionAgent()
        prediction = agent.predict_expected_salary(skills, experience, location, currency)
        return JsonResponse(success_response(prediction))
    except (ValueError, TypeError):
        return JsonResponse(error_response("Invalid prediction input"), status=400)
    except Exception as e:
        logger.error("predict_salary_view failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def recommend_jobs_view(request):
    """GET /api/v1/seeker/recommendations - recommends matching active jobs."""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        seeker = request.seeker
        skills = seeker.skills or []
        experience = float(seeker.resume_data.get("total_experience_years", 0.0)) if isinstance(seeker.resume_data, dict) else 0.0
        location = seeker.location or "Remote"

        limit = int(request.GET.get("limit", 5))
        limit = max(1, min(limit, 50))

        agent = JobRecommendationAgent()
        recommendations = agent.recommend_jobs(skills, experience, location, limit)
        return JsonResponse(success_response(recommendations))
    except (ValueError, TypeError):
        return JsonResponse(error_response("Invalid limit parameter"), status=400)
    except Exception as e:
        logger.error("recommend_jobs_view failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@rate_limit_ip(20, 60, "ml_ats_score")
def ats_score_view(request):
    """POST /api/v1/seeker/ats-score - fast local resume ATS scoring."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_dict(request)
        if err_resp is not None:
            return err_resp
        resume_text = data.get("resume_text", "")
        job_description = data.get("job_description", "")
        job_id = data.get("job_id")

        if job_id and not job_description:
            session = Session.objects.filter(id=job_id, status="active").first()
            if not session:
                return JsonResponse(error_response("Job not found"), status=404)
            job_description = session.job_description

        if not resume_text or not job_description:
            return JsonResponse(error_response("Both resume_text and job_description or job_id are required"), status=400)

        from api.services.ats_service import calculate_unified_ats_score
        result = calculate_unified_ats_score({}, job_description, resume_text=resume_text)
        return JsonResponse(success_response(result))
    except Exception as e:
        logger.error("ats_score_view failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_recruiter_jwt
def cluster_skills_view(request):
    """POST /api/v1/recruiter/cluster-skills - cluster unmapped skills using KMeans."""
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_dict(request)
        if err_resp is not None:
            return err_resp
        skills = data.get("skills", [])
        n_clusters = int(data.get("n_clusters", 5))
        n_clusters = max(1, min(n_clusters, 20))

        if not skills or not isinstance(skills, list):
            return JsonResponse(error_response("A list of skills is required"), status=400)

        agent = SkillNormalizationAgent()
        clusters = agent.cluster_unmapped_skills(skills, n_clusters)
        return JsonResponse(success_response(clusters))
    except (ValueError, TypeError):
        return JsonResponse(error_response("Invalid clustering input"), status=400)
    except Exception as e:
        logger.error("cluster_skills_view failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
