import json
import os
import re
import uuid
import secrets
import logging
from datetime import timedelta
from functools import wraps

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from api.models import (
    Session, SessionRound, Candidate, MCQQuestion, CodingProblem,
    ApplicantRoundAttempt, RoundType, JobApplication, Notification, SeekerMockAttempt
)
from api.decorators import require_api_key
from models.schemas import success_response, error_response
from agents.round_recommendation_agent import RoundRecommendationAgent
from agents.interview_agent import InterviewAgent
from openai import OpenAI
from api.services.email_service import (
    send_round_completed_to_recruiter,
)

logger = logging.getLogger(__name__)

PROBLEM_CALL_MAPPING = {
    "two-sum": {
        "python": "two_sum(inp['nums'], inp['target'])",
        "javascript": "twoSum(inp.nums, inp.target)"
    },
    "valid-parentheses": {
        "python": "is_valid(inp['s'])",
        "javascript": "isValid(inp.s)"
    }
}


from api.services.assessment_invitation_service import (
    SUBMITTED_STATUSES,
    build_advisory_result_note,
    check_locked_or_idempotent,
    compute_submission_digest,
    get_invitation_status,
    issue_round_invitation,
    resolve_attempt_by_token,
    session_has_dependent_round_records,
)
from api.services.assessment_result_release_service import (
    compute_release_state,
    is_attempt_released_to_candidate,
)
from api.services.candidate_experience_service import (
    resolve_attempt_from_portal_launch_token,
)
from api.services.proctoring_prerequisites import (
    evaluate_proctoring_prerequisites,
    require_proctoring_prerequisites,
)


def _emit_assessment_submitted_notification(attempt):
    """Create a single neutral, deduplicated seeker notification on fresh submission."""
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
        title = f"Assessment Submitted: {round_name}"[:255]
        message = (
            f"Your submission for {round_name} has been received and is pending human review."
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
            "Assessment submitted notification failed (attempt=%s): %s",
            getattr(attempt, "id", ""),
            type(notif_err).__name__,
        )


def _check_attempt_deadline(attempt, sr):
    """
    Phase 3E server-side assessment deadline enforcement.
    Uses existing SessionRound fields (zero schema changes required):
      - `started_at + time_limit_minutes + late_grace_seconds`
      - `deadline_at + late_grace_seconds` (when `deadline_at` is set)
    Returns a 403 JsonResponse if expired, or None when within window.
    """
    now = timezone.now()
    grace_seconds = max(0, int(getattr(sr, "late_grace_seconds", 0) or 0))
    time_limit_minutes = int(getattr(sr, "time_limit_minutes", 0) or 0)
    if attempt.started_at is not None and time_limit_minutes > 0:
        elapsed_limit = attempt.started_at + timedelta(minutes=time_limit_minutes, seconds=grace_seconds)
        if now > elapsed_limit:
            return JsonResponse(
                {
                    "success": False,
                    "data": {"code": "deadline_exceeded", "expired": True},
                    "error": "Assessment time limit has expired.",
                },
                status=403,
            )
    round_deadline = getattr(sr, "deadline_at", None)
    if round_deadline is not None and now > (round_deadline + timedelta(seconds=grace_seconds)):
        return JsonResponse(
            {
                "success": False,
                "data": {"code": "deadline_exceeded", "expired": True},
                "error": "Assessment round deadline has passed.",
            },
            status=403,
        )
    return None


def _looks_like_jwt(token) -> bool:
    if not isinstance(token, str):
        return False
    cleaned = token.strip()
    parts = cleaned.split(".")
    return len(parts) == 3 and cleaned.startswith("eyJ") and all(parts)


def _resolve_assessment_token(token):
    if _looks_like_jwt(token):
        return resolve_attempt_from_portal_launch_token(token)
    return resolve_attempt_by_token(token)


def require_test_token(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        token = request.GET.get("token", "") or request.POST.get("token", "")
        
        if not token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header and auth_header.startswith("Bearer "):
                token = auth_header.split(" ", 1)[1]

        if not token:
            try:
                body_data = json.loads(request.body)
                token = body_data.get("token", "")
            except Exception:
                pass

        attempt, err = _resolve_assessment_token(token)
        if err is not None:
            status_code, _code, message = err
            return JsonResponse(error_response(message), status=status_code)

        request.attempt = attempt
        request.candidate = attempt.candidate
        request.round = attempt.round
        return view_func(request, *args, **kwargs)
    return _wrapped


# ─── COMPANY SIDE ENDPOINTS ───────────────────────────────────────────────────

@csrf_exempt
@require_api_key
def recommend_rounds(request, session_id):
    """
    POST /api/v1/sessions/<session_id>/recommend-rounds
    Job title + description from session used to generate AI round recommendations.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    if session_id == "new":
        try:
            data = json.loads(request.body or "{}")
            if not isinstance(data, dict):
                return JsonResponse(error_response("Invalid JSON"), status=400)
            job_title = data.get("job_title", "")
            job_description = data.get("job_description", "")
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)

        agent = RoundRecommendationAgent()
        recommendation = agent.recommend(job_title, job_description)
        return JsonResponse(success_response(recommendation))

    try:
        session_uuid = uuid.UUID(str(session_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid session ID"), status=400)

    session = Session.objects.filter(id=session_uuid).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    agent = RoundRecommendationAgent()
    recommendation = agent.recommend(session.job_title, session.job_description)
    return JsonResponse(success_response(recommendation))


def generate_coding_problems_for_job(job_title, job_description):
    from agents.llm import RotateLLMClient
    from api.models import CodingProblem
    import json
    import logging
    logger = logging.getLogger(__name__)

    llm = RotateLLMClient(agent_name="round_evaluation")
    prompt = f"""
You are an expert software engineering interviewer. Generate exactly 2 programming challenges (one Easy, one Medium) tailored to the following role:
Job Title: {job_title}
Job Description: {job_description}

Provide complete programming questions that can be evaluated automatically.
For each problem, you MUST include:
1. Title
2. Slug (kebab-case, e.g. "reverse-string")
3. Difficulty ('easy' or 'medium')
4. Description (markdown explanation of the problem, input/output specifications)
5. Starter code in both Python and JavaScript. Python function names must be snake_case, JS must be camelCase.
6. At least 3 test cases for automatic evaluation.
   - Each test case must have 'input' (a dictionary of input arguments) and 'expected_output' (the expected return value).
   - Keep input arguments simple (e.g. strings, integers, arrays of integers/strings) so the execution runner can parse and run them easily.
   - Avoid complex custom objects or inputs.
7. Constraints (list of strings)
8. Examples (list of dicts with 'input' and 'output' strings)

Return ONLY valid JSON in this format:
{{
  "problems": [
    {{
      "title": "Reverse String",
      "slug": "reverse-string",
      "difficulty": "easy",
      "description": "Write a function that reverses a string...",
      "examples": [
        {{"input": "s = 'hello'", "output": "'olleh'"}}
      ],
      "constraints": [
        "1 <= s.length <= 100"
      ],
      "starter_code": {{
        "python": "def reverse_string(s):\n    pass",
        "javascript": "function reverseString(s) {{\n}}"
      }},
      "test_cases": [
        {{"input": {{"s": "hello"}}, "expected_output": "olleh"}}
      ],
      "tags": ["string"]
    }}
  ]
}}
"""
    try:
        response = llm.chat.completions.create(
            model="gemini-2.5-flash",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            response_format={"type": "json_object"},
            timeout=20
        )
        raw = response.choices[0].message.content.strip()
        data = json.loads(raw)
        
        problems_to_save = []
        for p in data.get("problems", []):
            slug = p.get("slug") or p.get("title").lower().replace(" ", "-")
            problem, created = CodingProblem.objects.get_or_create(
                slug=slug,
                defaults={
                    "title": p["title"],
                    "difficulty": p["difficulty"],
                    "description": p["description"],
                    "examples": p["examples"],
                    "constraints": p["constraints"],
                    "starter_code": p["starter_code"],
                    "test_cases": p["test_cases"],
                    "tags": p.get("tags", [])
                }
            )
            problems_to_save.append({"slug": problem.slug, "difficulty": problem.difficulty})

        if not problems_to_save:
            return _fallback_coding_problems(job_title)

        return problems_to_save
    except Exception as e:
        logger.error("generate_coding_problems_for_job failed (%s); using fallback problems", type(e).__name__)
        return _fallback_coding_problems(job_title)


def _fallback_coding_problems(job_title):
    from api.models import CodingProblem
    fallback_data = [
        {
            "title": f"Array Two Sum - {job_title or 'Engineering'}",
            "slug": "two-sum-challenge",
            "difficulty": "easy",
            "description": "Given an array of integers `nums` and an integer `target`, return indices of the two numbers such that they add up to `target`.",
            "examples": [{"input": "nums = [2,7,11,15], target = 9", "output": "[0,1]"}],
            "constraints": ["2 <= nums.length <= 10^4", "-10^9 <= nums[i] <= 10^9"],
            "starter_code": {
                "python": "def two_sum(nums, target):\n    # Write your solution here\n    pass",
                "javascript": "function twoSum(nums, target) {\n    // Write your solution here\n}"
            },
            "test_cases": [
                {"input": {"nums": [2, 7, 11, 15], "target": 9}, "expected_output": [0, 1]},
                {"input": {"nums": [3, 2, 4], "target": 6}, "expected_output": [1, 2]}
            ],
            "tags": ["array", "hash-table"]
        },
        {
            "title": f"Valid Parentheses - {job_title or 'Engineering'}",
            "slug": "valid-parentheses-challenge",
            "difficulty": "medium",
            "description": "Given a string `s` containing just the characters '(', ')', '{', '}', '[' and ']', determine if the input string is valid.",
            "examples": [{"input": "s = '()[]{}'", "output": "true"}],
            "constraints": ["1 <= s.length <= 10^4"],
            "starter_code": {
                "python": "def is_valid(s):\n    # Write your solution here\n    pass",
                "javascript": "function isValid(s) {\n    // Write your solution here\n}"
            },
            "test_cases": [
                {"input": {"s": "()[]{}"}, "expected_output": True},
                {"input": {"s": "(]"}, "expected_output": False}
            ],
            "tags": ["stack", "string"]
        }
    ]
    saved = []
    for item in fallback_data:
        problem, _ = CodingProblem.objects.get_or_create(
            slug=item["slug"],
            defaults={
                "title": item["title"],
                "difficulty": item["difficulty"],
                "description": item["description"],
                "examples": item["examples"],
                "constraints": item["constraints"],
                "starter_code": item["starter_code"],
                "test_cases": item["test_cases"],
                "tags": item["tags"]
            }
        )
        saved.append({"slug": problem.slug, "difficulty": problem.difficulty})
    return saved


def auto_progress_candidate(candidate, session, round_score, attempt=None):
    """
    PHASE 3A / 3G HUMAN-CONTROL SAFEGUARD:
    Automatic score-based hiring, rejection, round progression, status mutation,
    and next-round token creation are DISABLED.

    Returns an advisory-only dictionary. All actual pipeline stage transitions
    must go through candidate_pipeline_service.transition_candidate_stage()
    with explicit human authorization, versioning, and immutable audit events.
    """
    passing_threshold = 50
    if attempt is not None and getattr(attempt, "round", None) is not None:
        passing_threshold = getattr(attempt.round, "passing_score", 50)
    logger.info(
        "auto_progress_candidate skipped (human-control safeguard active; candidate_id=%s)",
        getattr(candidate, "id", ""),
    )
    return build_advisory_result_note(round_score, passing_threshold)


def configure_session_rounds_data(session, rounds_data):
    """
    Reusable helper for configuring SessionRound records for a session.
    Preserves validation and the Phase 3A.2 409 destructive-replacement guard
    when dependent recruitment records exist.

    Returns:
        (created_or_updated_rounds, status_code, error_message)
    """
    if not isinstance(rounds_data, list):
        return None, 400, "rounds must be a list"

    valid_round_types = set(RoundType.values)
    normalized_specs = []
    seen_round_numbers = set()

    for idx, r in enumerate(rounds_data):
        if not isinstance(r, dict):
            return None, 400, f"Round at index {idx} must be an object"

        name = str(r.get("name") or f"Round {idx + 1}").strip()[:100]
        if not name:
            name = f"Round {idx + 1}"

        raw_round_type = (r.get("round_type") or "").strip().lower()
        if not raw_round_type:
            name_lower = name.lower()
            if "mcq" in name_lower or "aptitude" in name_lower:
                round_type = "mcq"
            elif "coding" in name_lower or "programming" in name_lower:
                round_type = "coding"
            elif "human" in name_lower:
                round_type = "human_interview"
            else:
                round_type = "interview"
        else:
            if raw_round_type not in valid_round_types:
                return None, 400, f"Invalid round_type '{raw_round_type}' at index {idx}"
            round_type = raw_round_type

        try:
            raw_tl = r.get("time_limit_minutes", 30)
            if isinstance(raw_tl, bool):
                raise ValueError("bool")
            time_limit = int(raw_tl)
            if time_limit <= 0:
                return None, 400, f"time_limit_minutes must be positive at index {idx}"
        except (TypeError, ValueError):
            return None, 400, f"Invalid time_limit_minutes at index {idx}"

        try:
            raw_ps = r.get("passing_score", 50)
            if isinstance(raw_ps, bool):
                raise ValueError("bool")
            passing_score = int(raw_ps)
            if passing_score < 0 or passing_score > 100:
                return None, 400, f"passing_score must be between 0 and 100 at index {idx}"
        except (TypeError, ValueError):
            return None, 400, f"Invalid passing_score at index {idx}"

        try:
            raw_order = r.get("order")
            if raw_order is not None:
                if isinstance(raw_order, bool):
                    raise ValueError("bool")
                round_num = int(raw_order)
            else:
                round_num = idx + 1
            if round_num <= 0:
                return None, 400, f"round order must be positive at index {idx}"
        except (TypeError, ValueError):
            return None, 400, f"Invalid round order at index {idx}"

        if round_num in seen_round_numbers:
            return None, 400, f"Duplicate round_number {round_num}"
        seen_round_numbers.add(round_num)

        mcq_count = 0
        if round_type == "mcq":
            try:
                raw_mc = r.get("mcq_question_count", 30)
                if isinstance(raw_mc, bool):
                    raise ValueError("bool")
                mcq_count = int(raw_mc)
                if mcq_count <= 0:
                    return None, 400, f"mcq_question_count must be positive at index {idx}"
            except (TypeError, ValueError):
                return None, 400, f"Invalid mcq_question_count at index {idx}"

        custom_question_ids = r.get("custom_question_ids", []) or []
        custom_slugs = r.get("custom_slugs", []) or []
        coding_problems = r.get("coding_problems", []) if round_type == "coding" else []
        interview_questions = r.get("interview_questions", []) if round_type == "interview" else []

        if not isinstance(custom_question_ids, list) or not isinstance(custom_slugs, list):
            return None, 400, f"custom_question_ids and custom_slugs must be lists at index {idx}"
        if not isinstance(coding_problems, list) and coding_problems is not None:
            return None, 400, f"coding_problems must be a list at index {idx}"
        if not isinstance(interview_questions, list):
            return None, 400, f"interview_questions must be a list at index {idx}"

        human_interview_url = None
        if round_type == "human_interview":
            raw_hi_url = str(r.get("human_interview_url") or "").strip()
            if raw_hi_url:
                if not raw_hi_url.startswith("https://"):
                    return None, 400, f"human_interview_url must use https:// at index {idx}"
                human_interview_url = raw_hi_url

        normalized_specs.append({
            "round_type": round_type,
            "round_num": round_num,
            "name": name,
            "time_limit": time_limit,
            "passing_score": passing_score,
            "mcq_count": mcq_count,
            "custom_question_ids": custom_question_ids,
            "custom_slugs": custom_slugs,
            "coding_problems": coding_problems or [],
            "interview_questions": interview_questions,
            "human_interview_url": human_interview_url,
            "human_interview_notes": str(r.get("human_interview_notes") or "") if round_type == "human_interview" else "",
        })

    session_id_str = str(session.id)

    # Phase 3A.2: Prevent destructive cascade replacement when dependent recruitment
    # records (attempts, invitations, submissions, proctoring consents/recordings) exist.
    with transaction.atomic():
        locked_session = Session.objects.select_for_update().get(id=session.id)
        dep_counts = session_has_dependent_round_records(locked_session)
        if dep_counts:
            return (
                None,
                409,
                "Cannot replace rounds because existing invitations, attempts, submissions, "
                "or proctoring records depend on this session's rounds. "
                "Update round metadata safely via PATCH /api/v1/sessions/<id> or create a new session.",
            )

        SessionRound.objects.filter(session=locked_session).delete()
        created_rounds = []
        for spec in normalized_specs:
            round_type = spec["round_type"]

            if spec["custom_question_ids"] and round_type == "mcq":
                for qid in spec["custom_question_ids"]:
                    try:
                        q_uuid = uuid.UUID(str(qid))
                    except (ValueError, TypeError, AttributeError):
                        continue
                    mq = MCQQuestion.objects.filter(id=q_uuid).first()
                    if mq:
                        if not isinstance(mq.tags, list):
                            mq.tags = []
                        if session_id_str not in mq.tags:
                            mq.tags.append(session_id_str)
                            mq.save(update_fields=["tags"])

            if spec["custom_slugs"] and round_type == "coding":
                for slug in spec["custom_slugs"]:
                    cp = CodingProblem.objects.filter(slug=slug).first()
                    if cp:
                        if not isinstance(cp.tags, list):
                            cp.tags = []
                        if session_id_str not in cp.tags:
                            cp.tags.append(session_id_str)
                            cp.save(update_fields=["tags"])

            coding_problems = spec["coding_problems"] if round_type == "coding" else []
            if round_type == "coding":
                if spec["custom_slugs"]:
                    coding_problems = [{"slug": slug, "difficulty": "medium"} for slug in spec["custom_slugs"]]
                elif not coding_problems or len(coding_problems) <= 2:
                    try:
                        custom_probs = generate_coding_problems_for_job(
                            locked_session.job_title, locked_session.job_description
                        )
                        if custom_probs:
                            coding_problems = custom_probs
                    except Exception as e:
                        logger.error("Failed to generate custom coding problems (%s)", type(e).__name__)
                        coding_problems = _fallback_coding_problems(locked_session.job_title)

                if not coding_problems:
                    coding_problems = _fallback_coding_problems(locked_session.job_title)

            if coding_problems is None:
                coding_problems = []

            sr = SessionRound.objects.create(
                session=locked_session,
                round_type=round_type,
                round_number=spec["round_num"],
                name=spec["name"],
                time_limit_minutes=spec["time_limit"],
                mcq_question_count=spec["mcq_count"] if round_type == "mcq" else 0,
                coding_problems=coding_problems,
                interview_questions=spec["interview_questions"] if round_type == "interview" else [],
                human_interview_url=spec["human_interview_url"],
                human_interview_notes=spec["human_interview_notes"],
                passing_score=spec["passing_score"],
            )
            created_rounds.append(sr)

        # Keep legacy Session.rounds JSON synchronized with SessionRound rows so
        # candidate-facing serialization (candidate_experience_service) always reflects
        # configured rounds and approved/released feedback.
        locked_session.rounds = [
            {
                "name": sr.name,
                "order": sr.round_number,
                "round_type": sr.round_type,
                "passing_score": sr.passing_score,
                "time_limit_minutes": sr.time_limit_minutes,
                "interviewer": "",
                "result_announcement_date": (
                    sr.result_announce_at.isoformat() if sr.result_announce_at else None
                ),
            }
            for sr in created_rounds
        ]
        locked_session.save(update_fields=["rounds", "updated_at"])

    return created_rounds, 200, None


@csrf_exempt
@require_api_key
def create_session_rounds(request, session_id):
    """
    POST /api/v1/sessions/<session_id>/rounds
    Saves rounds configured by company and generates test attempt tokens.
    Refuses destructive replacement (409) when attempts already exist.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        uuid.UUID(str(session_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid session ID"), status=400)

    session = Session.objects.filter(id=session_id).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid JSON"), status=400)
        rounds_list = data.get("rounds", [])
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    created_rounds, status_code, error_msg = configure_session_rounds_data(session, rounds_list)
    if error_msg is not None:
        if status_code == 409:
            return JsonResponse(
                {
                    **error_response(error_msg),
                    "code": "destructive_round_replacement_blocked",
                    "dependent_records": session_has_dependent_round_records(session),
                },
                status=409,
            )
        return JsonResponse(error_response(error_msg), status=status_code)

    # Phase 3A.1: Do NOT eagerly create hashed ApplicantRoundAttempt rows here.
    # Discarding the one-time raw token on round creation produces unusable dead
    # invitations and blocks generate_test_links(round_id=...) from issuing a usable link.
    # Issue invitations explicitly per candidate and round via generate_test_links().
    return JsonResponse(success_response({
        "message": "Rounds saved successfully",
        "rounds_created": len(created_rounds),
    }))


@csrf_exempt
@require_api_key
def get_session_rounds(request, session_id):
    """
    GET /api/v1/sessions/<session_id>/rounds
    Gets rounds configured for a session.
    """
    session = Session.objects.filter(id=session_id).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    rounds = SessionRound.objects.filter(session=session).order_by("round_number")
    data = []
    for r in rounds:
        data.append({
            "id": str(r.id),
            "round_type": r.round_type,
            "round_number": r.round_number,
            "name": r.name,
            "time_limit_minutes": r.time_limit_minutes,
            "mcq_question_count": r.mcq_question_count,
            "coding_problems": r.coding_problems,
            "interview_questions": r.interview_questions
        })
    return JsonResponse(success_response(data))


@csrf_exempt
@require_api_key
def generate_interview_questions(request, session_id, round_id):
    """
    POST /api/v1/sessions/<session_id>/rounds/<round_id>/generate-questions
    Generates AI interview questions merged with manual questions.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    session = Session.objects.filter(id=session_id).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    sr = SessionRound.objects.filter(id=round_id, session=session).first()
    if not sr:
        return JsonResponse(error_response("Round not found"), status=404)

    try:
        data = json.loads(request.body)
        manual_questions = data.get("manual_questions", [])
        total_questions = int(data.get("total_questions", 5))
        candidate_id = data.get("candidate_id")
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    # Resolve candidate resume context if candidate_id is provided (scoped strictly to session)
    candidate_resume = {}
    if candidate_id:
        try:
            cand_uuid = uuid.UUID(str(candidate_id))
        except (ValueError, TypeError, AttributeError):
            return JsonResponse(error_response("Invalid candidate ID"), status=400)
        candidate = Candidate.objects.filter(
            id=cand_uuid,
            session=session,
            deleted_at__isnull=True,
        ).first()
        if candidate:
            candidate_resume = candidate.raw_resume_data or {}

    agent = InterviewAgent()
    questions = agent.generate_questions(
        job_title=session.job_title,
        job_description=session.job_description,
        candidate_resume=candidate_resume,
        manual_questions=manual_questions,
        total_questions=total_questions
    )

    sr.interview_questions = questions
    sr.save()

    return JsonResponse(success_response(questions))


@csrf_exempt
@require_api_key
def get_applicant_results(request, session_id):
    """
    GET /api/v1/sessions/<session_id>/applicant-results
    Admin side detailed dashboard results for all candidates.
    """
    try:
        session_uuid = uuid.UUID(str(session_id))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid session ID"), status=400)

    session = Session.objects.filter(id=session_uuid).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    from django.db.models import Prefetch
    candidates = Candidate.objects.filter(session=session, deleted_at__isnull=True).prefetch_related(
        Prefetch(
            'round_attempts',
            queryset=ApplicantRoundAttempt.objects.select_related('round')
        )
    )
    results = []

    for c in candidates:
        attempts = c.round_attempts.all()
        attempts_data = []
        overall_scores_sum = 0
        valid_scores_count = 0

        for a in attempts:
            scores = {
                "mcq": a.mcq_score,
                "coding": a.coding_score,
                "interview": a.interview_score,
                "human_interview": a.human_interview_score,
                "proctoring": a.proctoring_score,
            }
            primary_score = scores.get(a.round.round_type)

            if primary_score is not None:
                overall_scores_sum += primary_score
                valid_scores_count += 1

            attempts_data.append({
                "attempt_id": str(a.id),
                "round_id": str(a.round.id),
                "round_type": a.round.round_type,
                "round_name": a.round.name,
                "passing_score": getattr(a.round, "passing_score", 50),
                "status": a.status,
                "started_at": a.started_at,
                "submitted_at": a.submitted_at,
                "mcq_score": a.mcq_score,
                "mcq_answers": a.mcq_answers,
                "coding_score": a.coding_score,
                "coding_submissions": a.coding_submissions,
                "interview_score": a.interview_score,
                "interview_transcript": a.interview_transcript,
                "interview_summary": a.interview_summary,
                "interview_recommendation": a.interview_recommendation,
                "interview_hiring_likelihood": a.interview_hiring_likelihood,
                "human_interview_score": a.human_interview_score,
                "proctoring_flags": a.proctoring_flags,
                "proctoring_score": a.proctoring_score,
                "token_prefix": a.token_prefix or "",
                "token_expires_at": a.token_expires_at.isoformat() if a.token_expires_at else None,
                "invitation_status": get_invitation_status(a),
                "result_released": is_attempt_released_to_candidate(a),
                "release_state": compute_release_state(a),
            })

        avg_score = round(overall_scores_sum / valid_scores_count, 2) if valid_scores_count > 0 else None

        results.append({
            "candidate_id": str(c.id),
            "name": c.name,
            "email": c.email,
            "phone": c.phone,
            "status": c.status,
            "match_score": c.match_score,
            "recommendation": c.recommendation,
            "attempts": attempts_data,
            "overall_score": avg_score
        })

    return JsonResponse(success_response(results))


@csrf_exempt
@require_api_key
def generate_test_links(request, session_id):
    """
    POST /api/v1/sessions/<session_id>/generate-test-links
    Generates attempts and access tokens for specific candidate(s) if not already created.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    session = Session.objects.filter(id=session_id).first()
    if not session:
        return JsonResponse(error_response("Session not found"), status=404)

    if str(session.company_id) != str(request.company.id):
        return JsonResponse(error_response("Permission denied"), status=403)

    try:
        data = json.loads(request.body)
        candidate_ids = data.get("candidate_ids", [])
        round_id = (data.get("round_id") or "").strip() or None
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    if round_id:
        rounds = SessionRound.objects.filter(id=round_id, session=session)
        if not rounds.exists():
            return JsonResponse(error_response("Round not found in session"), status=404)
    else:
        rounds = SessionRound.objects.filter(session=session)
    generated = []

    candidates = Candidate.objects.filter(id__in=candidate_ids, session=session, deleted_at__isnull=True)
    candidate_map = {str(c.id): c for c in candidates}

    for cid in candidate_ids:
        candidate = candidate_map.get(str(cid))
        if not candidate:
            continue

        cand_links = []
        for r in rounds:
            attempt, raw_token_once, created = issue_round_invitation(candidate, r, expires_in_days=7)
            entry = {
                "round_id": str(r.id),
                "round_name": r.name,
                "round_type": r.round_type,
                "token_prefix": attempt.token_prefix or "",
                "invitation_status": get_invitation_status(attempt),
                "already_issued": not created,
            }
            # Raw invitation token is returned strictly once on creation and never re-exposed later.
            if created and raw_token_once:
                entry["token"] = raw_token_once
                entry["link"] = f"/test/entry?token={raw_token_once}"
            cand_links.append(entry)
        generated.append({
            "candidate_id": str(candidate.id),
            "name": candidate.name,
            "links": cand_links
        })

    return JsonResponse(success_response(generated))


# ─── CANDIDATE SIDE ENDPOINTS ─────────────────────────────────────────────────

@csrf_exempt
def validate_test_token(request):
    """
    POST /api/v1/test/validate-token
    Validates token and returns basic context.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        data = json.loads(request.body)
        token = data.get("token")
    except Exception as e:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    if not token:
        return JsonResponse(error_response("Token is required"), status=400)

    attempt, err = _resolve_assessment_token(token)
    if err is not None:
        status_code, _code, message = err
        return JsonResponse(error_response(message), status=status_code)

    if attempt.candidate.deleted_at is not None:
        return JsonResponse(error_response("Invalid access token"), status=401)

    session = attempt.round.session

    # Fetch next/previous rounds for this candidate to show tab progress (never expose raw sibling tokens).
    sibling_attempts = ApplicantRoundAttempt.objects.select_related("round").filter(candidate=attempt.candidate).order_by("round__round_number")
    sibling_rounds = []
    for sa in sibling_attempts:
        sibling_rounds.append({
            "round_id": str(sa.round_id),
            "name": sa.round.name,
            "round_type": sa.round.round_type,
            "status": sa.status,
            "invitation_status": get_invitation_status(sa),
            "token_prefix": sa.token_prefix or "",
        })

    # Fetch JobApplication ID (defensively scoped to attempt session)
    app = JobApplication.objects.filter(
        candidate=attempt.candidate,
        session_id=attempt.round.session_id,
    ).first()
    application_id = str(app.id) if app else None

    # Server-authoritative prerequisites & mock flag (never trust client query params).
    prereqs = evaluate_proctoring_prerequisites(attempt)

    return JsonResponse(success_response({
        "valid": True,
        "is_mock_test": False,
        "round_type": attempt.round.round_type,
        "round_name": attempt.round.name,
        "round_number": attempt.round.round_number,
        "time_limit_minutes": attempt.round.time_limit_minutes,
        "candidate_name": attempt.candidate.name or "Candidate",
        "job_title": session.job_title,
        "company_name": session.company.name,
        "status": attempt.status,
        "sibling_rounds": sibling_rounds,
        "application_id": application_id,
        **prereqs,
    }))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def get_mcq_questions(request):
    """
    GET /api/v1/test/mcq-questions
    Shuffles and serves MCQ questions.
    """
    attempt = request.attempt
    sr = request.round

    if sr.round_type != "mcq":
        return JsonResponse(error_response("This endpoint is only valid for MCQ rounds."), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    deadline_err = _check_attempt_deadline(attempt, sr)
    if deadline_err is not None:
        return deadline_err

    if attempt.status == "pending":
        attempt.status = "in_progress"
        attempt.started_at = timezone.now()
        attempt.save()

    # If served question list doesn't exist, create it
    if not attempt.mcq_questions_served:
        count = sr.mcq_question_count or 10
        # Check if session-specific custom questions exist
        session_id = str(sr.session.id)
        from django.db import connection as _db_conn
        if _db_conn.vendor == "postgresql":
            session_questions = list(MCQQuestion.objects.filter(tags__contains=session_id))
        else:
            session_questions = [q for q in MCQQuestion.objects.all() if session_id in (q.tags or [])]
        
        if session_questions:
            questions = session_questions
        else:
            # Fallback to general pool questions
            if _db_conn.vendor == "postgresql":
                questions = list(MCQQuestion.objects.exclude(tags__contains=session_id))
            else:
                questions = [q for q in MCQQuestion.objects.all() if session_id not in (q.tags or [])]
            if not questions:
                questions = list(MCQQuestion.objects.all())

        import random
        # Use local RNG so concurrent/repeated attempts don't pollute global random state.
        rng = random.Random(sr.mcq_shuffle_seed) if sr.mcq_shuffle_seed is not None else random.Random()
        rng.shuffle(questions)
        selected_questions = questions[:count]
        attempt.mcq_questions_served = [str(q.id) for q in selected_questions]
        attempt.save()

    # Return details for all served questions
    served_uuids = attempt.mcq_questions_served
    questions = MCQQuestion.objects.filter(id__in=served_uuids)
    
    # Order them as they were stored in the served list
    questions_map = {str(q.id): q for q in questions}
    ordered_questions = []
    for qid in served_uuids:
        if qid in questions_map:
            q = questions_map[qid]
            ordered_questions.append({
                "id": str(q.id),
                "category": q.category,
                "question_text": q.question_text,
                "options": q.options
            })

    return JsonResponse(success_response(ordered_questions))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def submit_mcq(request):
    """
    POST /api/v1/test/submit-mcq
    Submits and auto-scores MCQ answers server-side for recruiter review.
    Never auto-advances/rejects/hires, never emails unreleased scores, and
    never returns scores to candidates.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.round.round_type != "mcq":
        return JsonResponse(error_response("This endpoint is only valid for MCQ rounds."), status=403)
    try:
        data = json.loads(request.body)
        answers = data.get("answers", {})  # e.g. {"uuid": "A"}
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)
    if not isinstance(data, dict) or not isinstance(answers, dict):
        return JsonResponse(error_response("answers must be an object"), status=400)

    idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
    clean_idem = (str(idempotency_key).strip()[:128] if idempotency_key else "") or None
    payload_digest = compute_submission_digest({"type": "mcq", "answers": answers})

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related(
            "candidate", "round", "round__session", "round__session__company"
        ).get(id=attempt.id)

        state, conflict_msg = check_locked_or_idempotent(locked, clean_idem, payload_digest)
        if state == "replay":
            # Phase 3A.2: Do NOT expose unreleased MCQ score/threshold/counts to candidates.
            return JsonResponse(success_response({
                "status": "submitted",
                "submitted": True,
                "result_released": False,
                "result_email_released": False,
                "idempotent_replay": True,
                "message": "Your assessment has been submitted and is pending review.",
                "advisory": {
                    "human_review_required": True,
                    "auto_decision_applied": False,
                },
            }))
        if state == "conflict":
            return JsonResponse(error_response(conflict_msg), status=409)

        deadline_err = _check_attempt_deadline(locked, locked.round)
        if deadline_err is not None:
            return deadline_err

        served_uuids = locked.mcq_questions_served
        if not served_uuids:
            return JsonResponse(error_response("No questions served yet for this attempt"), status=400)

        questions = MCQQuestion.objects.filter(id__in=served_uuids)
        correct_count = 0
        total_count = len(served_uuids)

        for q in questions:
            submitted_option = answers.get(str(q.id))
            if isinstance(submitted_option, str) and submitted_option.strip().upper() == q.correct_option.strip().upper():
                correct_count += 1

        score = round((correct_count / total_count) * 100, 2) if total_count > 0 else 0.0
        now = timezone.now()

        saved_meta = dict(locked.autosaved_payload) if isinstance(locked.autosaved_payload, dict) else {}
        saved_meta["_submission_digest"] = payload_digest
        saved_meta["_mcq_correct_count"] = correct_count

        locked.mcq_answers = answers
        locked.mcq_score = score
        locked.overall_score = score
        locked.submitted_at = now
        locked.locked_at = now
        locked.status = "submitted"
        locked.submission_idempotency_key = clean_idem
        locked.autosaved_payload = saved_meta
        locked.save()
        attempt = locked

    # Phase 3A / 3G human-control safeguard: advisory only — never auto-reject, auto-hire, or change pipeline_stage.
    advisory = build_advisory_result_note(score, attempt.round.passing_score)

    # Phase 3C.4: Neutral in-app notification on fresh submission only (zero score/summary).
    _emit_assessment_submitted_notification(attempt)
    _auto_finalize_proctoring_on_submit(attempt)

    # R1: Notify recruiter only (never send unreleased score email to candidate)
    try:
        cand = locked.candidate
        sess = locked.round.session
        company = sess.company
        if company and company.email:
            send_round_completed_to_recruiter(
                recruiter_email=company.email,
                company_name=company.name,
                candidate_name=cand.name,
                job_title=sess.job_title,
                round_name=locked.round.name,
                round_type=locked.round.round_type or "mcq",
                score=score,
                session_id=str(sess.id),
            )
    except Exception as r1_err:
        logger.warning("R1 MCQ recruiter email failed (%s)", type(r1_err).__name__)

    # Phase 3A.2: Scores remain stored internally for recruiters (get_applicant_results /
    # pipeline) and are NEVER returned to candidates until explicitly released
    # (result_announcement_date passed OR attempt.status == "evaluated").
    # Phase 3A.1: Premature score email remains disabled.
    return JsonResponse(success_response({
        "status": "submitted",
        "submitted": True,
        "result_released": False,
        "result_email_released": False,
        "idempotent_replay": False,
        "message": "Your assessment has been submitted and is pending review.",
        "advisory": {
            "human_review_required": True,
            "auto_decision_applied": False,
        },
    }))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def get_coding_problems(request):
    """
    GET /api/v1/test/coding-problems
    Gets details of coding problems for this round.
    """
    attempt = request.attempt
    sr = request.round

    if sr.round_type != "coding":
        return JsonResponse(error_response("This endpoint is only valid for coding rounds."), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    deadline_err = _check_attempt_deadline(attempt, sr)
    if deadline_err is not None:
        return deadline_err

    if attempt.status == "pending":
        attempt.status = "in_progress"
        attempt.started_at = timezone.now()
        attempt.save()

    slugs = [p.get("slug") for p in sr.coding_problems if p.get("slug")]
    problems = list(CodingProblem.objects.filter(slug__in=slugs))
    import random as _rnd
    _rnd.Random().shuffle(problems)
    
    data = []
    for p in problems:
        data.append({
            "slug": p.slug,
            "title": p.title,
            "difficulty": p.difficulty,
            "description": p.description,
            "examples": p.examples,
            "constraints": p.constraints,
            "starter_code": p.starter_code
        })

    return JsonResponse(success_response(data))


_MAX_CODE_RUN_BODY_BYTES = 300_000
_FALLBACK_CODING_SLUGS = frozenset({"two-sum-challenge", "valid-parentheses-challenge"})


def _validate_code_run_payload(data):
    """Validate and bound code-execution request payload without logging sensitive content."""
    from api.services.piston_sandbox import LANGUAGE_VERSIONS, MAX_CODE_CHARS, MAX_CUSTOM_INPUT_CHARS

    if not isinstance(data, dict):
        raise ValueError("Invalid request payload.")
    code = data.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ValueError("Code must be a non-empty string.")
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(f"Code exceeds maximum allowed length ({MAX_CODE_CHARS} characters).")

    language = str(data.get("language") or "").lower().strip()
    if language not in LANGUAGE_VERSIONS:
        raise ValueError("Unsupported language.")

    slug = str(data.get("slug") or "").strip()
    if not slug or len(slug) > 120:
        raise ValueError("A valid problem slug is required.")

    custom_input_raw = data.get("custom_input", None)
    if custom_input_raw is not None:
        if not isinstance(custom_input_raw, str):
            raise ValueError("custom_input must be a string.")
        if len(custom_input_raw) > MAX_CUSTOM_INPUT_CHARS:
            raise ValueError(f"custom_input exceeds maximum allowed length ({MAX_CUSTOM_INPUT_CHARS} characters).")
    return code, language, slug, custom_input_raw


def _check_mock_attempt_ownership(seeker, raw_attempt_id, slug):
    """If attempt_id is provided on seeker code-run endpoints, enforce ownership, lock, and slug binding."""
    if raw_attempt_id is None or raw_attempt_id == "":
        return None
    try:
        attempt_uuid = uuid.UUID(str(raw_attempt_id).strip())
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid attempt_id."), status=400)
    mock_attempt = SeekerMockAttempt.objects.filter(id=attempt_uuid, seeker=seeker).first()
    if not mock_attempt:
        return JsonResponse(error_response("Mock attempt not found"), status=404)
    if mock_attempt.attempt_type != "coding":
        return JsonResponse(error_response("Code execution is only allowed on coding mock attempts."), status=403)
    if mock_attempt.status == "submitted":
        return JsonResponse(error_response("This mock attempt has already been submitted."), status=409)
    allowed_slugs = {
        q.get("slug")
        for q in (mock_attempt.questions or [])
        if isinstance(q, dict) and q.get("slug")
    }
    if allowed_slugs and slug not in allowed_slugs:
        return JsonResponse(error_response("Problem does not belong to this mock attempt."), status=403)
    return None


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def run_code(request):
    """
    POST /api/v1/test/run-code
    Runs preview code against public test cases or custom input via non-trusted
    external providers only (never authoritative grading evidence).
    Local host execution fallbacks are disabled; fails closed (HTTP 503 / 429).
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.round.round_type != "coding":
        return JsonResponse(error_response("Code execution is only allowed on coding rounds"), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This assessment attempt has already been submitted and locked."), status=409)
    deadline_err = _check_attempt_deadline(attempt, attempt.round)
    if deadline_err is not None:
        return deadline_err

    if len(request.body or b"") > _MAX_CODE_RUN_BODY_BYTES:
        return JsonResponse(error_response("Request payload too large."), status=400)

    try:
        data = json.loads(request.body)
        code, language, slug, custom_input_raw = _validate_code_run_payload(data)
    except ValueError:
        return JsonResponse(error_response("Invalid file format or content."), status=400)
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    # Reject forged/mismatched client-supplied ownership identifiers.
    if data.get("attempt_id") is not None and str(data.get("attempt_id")) != str(attempt.id):
        return JsonResponse(error_response("Forbidden: attempt_id does not match authenticated token"), status=403)
    if data.get("candidate_id") is not None and str(data.get("candidate_id")) != str(attempt.candidate_id):
        return JsonResponse(error_response("Forbidden: candidate_id does not match authenticated token"), status=403)
    if data.get("session_id") is not None and str(data.get("session_id")) != str(attempt.round.session_id):
        return JsonResponse(error_response("Forbidden: session_id does not match authenticated token"), status=403)

    round_problems = attempt.round.coding_problems or []
    allowed_slugs = {
        (p.get("slug") if isinstance(p, dict) else str(p))
        for p in round_problems
        if p
    }
    if not allowed_slugs or slug not in allowed_slugs:
        return JsonResponse(error_response("Problem does not belong to this assessment round"), status=403)

    problem = CodingProblem.objects.filter(slug=slug).first()
    if not problem:
        return JsonResponse(error_response("Problem not found"), status=404)

    is_custom_run = False
    if custom_input_raw is not None and custom_input_raw.strip() != "":
        is_custom_run = True
        try:
            parsed_input = json.loads(custom_input_raw)
            if not isinstance(parsed_input, dict):
                parsed_input = {"input": parsed_input}
        except Exception:
            parsed_input = {"input": custom_input_raw}

        test_cases = [{
            "input": parsed_input,
            "expected_output": None,
        }]
    else:
        test_cases = problem.test_cases

    if not test_cases:
        return JsonResponse(error_response("No test cases configured for this problem."), status=400)

    func_name = None
    if problem.starter_code and isinstance(problem.starter_code, dict):
        match = re.search(r'(?:def|function)\s+([a-zA-Z0-9_]+)\s*\(', problem.starter_code.get(language, ""))
        if match:
            func_name = match.group(1)

    call_override = PROBLEM_CALL_MAPPING.get(slug, {}).get(language)

    from api.services.piston_sandbox import (
        SANDBOX_UNAVAILABLE_MSG,
        SandboxRateLimitError,
        SandboxUnavailableError,
        _is_external_execution_enabled,
        execute_in_piston,
    )
    if not _is_external_execution_enabled():
        return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
    try:
        all_passed, run_results, user_stdout, user_stderr, elapsed_seconds, peak_memory_kb = execute_in_piston(
            code=code,
            language=language,
            test_cases=test_cases,
            func_name=func_name,
            call_code_override=call_override,
            is_custom_run=is_custom_run,
            actor_key=f"attempt:{attempt.id}",
        )
    except SandboxRateLimitError as rle:
        return JsonResponse(error_response(str(rle)), status=429)
    except SandboxUnavailableError:
        return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
    except ValueError:
        return JsonResponse(error_response("Invalid file format or content."), status=400)
    except Exception as e:
        logger.warning("Unexpected run_code error (%s)", type(e).__name__)
        return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)

    return JsonResponse(success_response({
        "all_passed": all_passed,
        "results": run_results,
        "user_stdout": user_stdout,
        "user_stderr": user_stderr,
        "execution_time_sec": elapsed_seconds,
        "memory_usage_kb": peak_memory_kb,
        "authoritative": False,
        "preview_only": True,
    }))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def submit_coding(request):
    """
    POST /api/v1/test/submit-coding
    Saves candidate coding submissions for manual recruiter review.
    Never trusts client-supplied all_passed/score, never auto-grades or
    assigns 0/fail when execution is disabled, never auto-advances/rejects,
    and never emails unreleased scores to candidates.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.round.round_type != "coding":
        return JsonResponse(error_response("This endpoint is only valid for coding rounds."), status=403)
    try:
        data = json.loads(request.body)
        submissions = data.get("submissions", [])
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)
    if not isinstance(data, dict) or not isinstance(submissions, list):
        return JsonResponse(error_response("submissions must be a list"), status=400)

    idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
    clean_idem = (str(idempotency_key).strip()[:128] if idempotency_key else "") or None

    # Phase 3A / 3D / 3G coding integrity safeguard: never trust client pass/score flags.
    if len(submissions) > 50:
        return JsonResponse(error_response("Too many coding submissions (max 50)."), status=400)
    allowed_slugs = {
        str(p.get("slug") if isinstance(p, dict) else p).strip()
        for p in (attempt.round.coding_problems or [])
        if p
    }
    sanitized_submissions = []
    client_reported_passed = 0
    for sub in submissions:
        if not isinstance(sub, dict):
            continue
        sub_slug = str(sub.get("slug") or "").strip()[:120]
        if allowed_slugs and sub_slug not in allowed_slugs:
            return JsonResponse(error_response(f"Unknown coding problem slug '{sub_slug}' for this round."), status=400)
        sub_code = str(sub.get("code") or "")
        if len(sub_code) > 100_000:
            return JsonResponse(error_response("Submitted code exceeds maximum allowed length (100,000 characters)."), status=400)
        reported = bool(sub.get("all_passed", False))
        if reported:
            client_reported_passed += 1
        sanitized_submissions.append({
            "slug": sub_slug,
            "language": str(sub.get("language") or "")[:32],
            "code": sub_code,
            "client_reported_all_passed": reported,
            "verified": False,
            "verification_status": "pending_verification",
        })

    total_problems = len(sanitized_submissions)
    payload_digest = compute_submission_digest({"type": "coding", "submissions": sanitized_submissions})

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related(
            "candidate", "round", "round__session", "round__session__company"
        ).get(id=attempt.id)

        state, conflict_msg = check_locked_or_idempotent(locked, clean_idem, payload_digest)
        if state == "replay":
            saved_meta = locked.autosaved_payload if isinstance(locked.autosaved_payload, dict) else {}
            return JsonResponse(success_response({
                "submitted": True,
                "status": "submitted",
                "authoritative_pass": None,
                "verified": False,
                "verification_status": "pending_verification",
                "client_reported_passed_count": saved_meta.get("_coding_client_reported_passed", 0),
                "total_problems": len(locked.coding_submissions or []),
                "idempotent_replay": True,
                "message": "Your coding submission has been saved for manual review.",
                "advisory": build_advisory_result_note(None, locked.round.passing_score),
            }))
        if state == "conflict":
            return JsonResponse(error_response(conflict_msg), status=409)

        deadline_err = _check_attempt_deadline(locked, locked.round)
        if deadline_err is not None:
            return deadline_err

        now = timezone.now()
        saved_meta = dict(locked.autosaved_payload) if isinstance(locked.autosaved_payload, dict) else {}
        saved_meta["_submission_digest"] = payload_digest
        saved_meta["_coding_client_reported_passed"] = client_reported_passed
        saved_meta["_coding_verification_status"] = "pending_verification"

        locked.coding_submissions = sanitized_submissions
        locked.coding_score = None
        locked.overall_score = None
        locked.submitted_at = now
        locked.locked_at = now
        locked.status = "submitted"
        locked.submission_idempotency_key = clean_idem
        locked.autosaved_payload = saved_meta
        locked.save()
        attempt = locked

    advisory = build_advisory_result_note(None, attempt.round.passing_score)

    # Phase 3C.4: Neutral in-app notification on fresh submission only (zero score/summary).
    _emit_assessment_submitted_notification(attempt)
    _auto_finalize_proctoring_on_submit(attempt)

    # R1: Notify recruiter that candidate submitted coding round (no authoritative score yet)
    try:
        cand = locked.candidate
        sess = locked.round.session
        company = sess.company
        if company and company.email:
            send_round_completed_to_recruiter(
                recruiter_email=company.email,
                company_name=company.name,
                candidate_name=cand.name,
                job_title=sess.job_title,
                round_name=locked.round.name,
                round_type=locked.round.round_type or "coding",
                score=None,
                session_id=str(sess.id),
            )
    except Exception as r1_err:
        logger.warning("R1 Coding recruiter email failed (%s)", type(r1_err).__name__)

    return JsonResponse(success_response({
        "submitted": True,
        "status": "submitted",
        "authoritative_pass": None,
        "verified": False,
        "verification_status": "pending_verification",
        "client_reported_passed_count": client_reported_passed,
        "total_problems": total_problems,
        "idempotent_replay": False,
        "message": "Your coding submission has been saved for manual review.",
        "advisory": advisory,
    }))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def get_interview_questions(request):
    """
    GET /api/v1/test/interview-questions
    Gets interview questions pre-generated for this candidate/session.
    """
    attempt = request.attempt
    sr = request.round

    if sr.round_type != "interview":
        return JsonResponse(error_response("This endpoint is only valid for interview rounds."), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    deadline_err = _check_attempt_deadline(attempt, sr)
    if deadline_err is not None:
        return deadline_err

    if attempt.status == "pending":
        attempt.status = "in_progress"
        attempt.started_at = timezone.now()
        attempt.save()

    # Generate questions dynamically on-demand if not already generated
    if not sr.interview_questions:
        agent = InterviewAgent()
        
        # Determine mode
        interview_mode = getattr(sr, "interview_mode", None)
        if not interview_mode:
            for r in (sr.session.rounds or []):
                if int(r.get("order", 0)) == sr.round_number:
                    interview_mode = r.get("interview_mode")
                    break
        if not interview_mode:
            r_name = (sr.name or "").lower()
            if "hr" in r_name or "behavioral" in r_name:
                interview_mode = "hr"
            elif "screening" in r_name:
                interview_mode = "screening"
            else:
                interview_mode = "technical"

        questions = agent.generate_questions(
            job_title=sr.session.job_title,
            job_description=sr.session.job_description,
            candidate_resume=attempt.candidate.raw_resume_data or {},
            manual_questions=[],
            total_questions=sr.mcq_question_count or 5,
            interview_mode=interview_mode
        )
        sr.interview_questions = questions
        sr.save()

    # Return questions list (only question texts and index)
    qs_served = []
    for idx, q in enumerate(sr.interview_questions):
        qs_served.append({
            "index": idx,
            "q": q.get("q")
        })

    return JsonResponse(success_response(qs_served))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def submit_interview_answer(request):
    """
    POST /api/v1/test/submit-interview-answer
    Submits a single transcribed answer and evaluates it server-side.
    Enforces round_type, row lock, submitted check, and HEAD time limit
    (started_at + time_limit_minutes). Never returns evaluation scores.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    sr = request.round

    if (sr.round_type or "") != "interview":
        return JsonResponse(error_response("This endpoint is only valid for interview rounds"), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    deadline_err = _check_attempt_deadline(attempt, sr)
    if deadline_err is not None:
        return deadline_err

    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid JSON"), status=400)
        q_idx = int(data.get("question_index"))
        answer_text = data.get("answer_text", "")
        audio_path = data.get("audio_path", "")
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    if not isinstance(answer_text, str):
        answer_text = ""
    # Never trust client-supplied server filesystem/storage paths for interview audio.
    audio_path = ""

    questions = sr.interview_questions or []
    if q_idx < 0 or q_idx >= len(questions):
        return JsonResponse(error_response("Invalid question index"), status=400)

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related("round", "round__session").get(id=attempt.id)
        if locked.locked_at is not None or locked.status in SUBMITTED_STATUSES or locked.submitted_at is not None:
            return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
        time_limit = int(getattr(locked.round, "time_limit_minutes", 0) or 0)
        grace_secs = int(getattr(locked.round, "late_grace_seconds", 0) or 0)
        if locked.started_at is not None and time_limit > 0:
            if timezone.now() > locked.started_at + timedelta(minutes=time_limit, seconds=max(0, grace_secs)):
                return JsonResponse(
                    {"success": False, "data": {"code": "deadline_exceeded", "expired": True}, "error": "Assessment time limit has expired."},
                    status=403,
                )

    question_obj = questions[q_idx]
    expected_keywords = question_obj.get("expected_keywords", [])

    agent = InterviewAgent()
    eval_res = agent.evaluate_answer(
        question=question_obj.get("q"),
        expected_keywords=expected_keywords,
        answer_text=answer_text,
        job_title=sr.session.job_title
    )

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().get(id=attempt.id)
        if locked.locked_at is not None or locked.status in SUBMITTED_STATUSES:
            return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)

        # Save to candidate attempt transcript (internal evaluation stays strictly in DB)
        transcript = list(locked.interview_transcript or [])
        existing_idx = None
        for i, t in enumerate(transcript):
            if t.get("question_index") == q_idx:
                existing_idx = i
                break

        now_iso = timezone.now().isoformat()
        answer_record = {
            "question_index": q_idx,
            "q": question_obj.get("q"),
            "answer_text": answer_text,
            "audio_path": audio_path,
            "relevance_score": eval_res.get("relevance_score"),
            "depth_score": eval_res.get("depth_score"),
            "accuracy_score": eval_res.get("accuracy_score"),
            "keywords_hit": eval_res.get("keywords_hit", []),
            "keywords_missed": eval_res.get("keywords_missed", []),
            "feedback": eval_res.get("feedback"),
            "asked_at": now_iso,
            "answered_at": now_iso,
        }

        if existing_idx is not None:
            transcript[existing_idx] = answer_record
        else:
            transcript.append(answer_record)

        locked.interview_transcript = transcript
        locked.save(update_fields=["interview_transcript"])

    # Phase 3B/3D confidentiality: never return real-time AI scores, keywords, or grading feedback
    return JsonResponse(success_response({
        "accepted": True,
        "saved": True,
        "question_index": q_idx,
        "feedback": "Thank you for recording your answer.",
    }))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def finalize_interview(request):
    """
    POST /api/v1/test/finalize-interview
    Finalizes the interview, storing evaluation data server-side for recruiters
    while returning a neutral response to the candidate.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    sr = request.round
    if sr.round_type != "interview":
        return JsonResponse(error_response("This endpoint is only valid for interview rounds."), status=403)
    try:
        data = json.loads(request.body or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
    clean_idem = (str(idempotency_key).strip()[:128] if idempotency_key else "") or None
    transcript = attempt.interview_transcript or []
    payload_digest = compute_submission_digest({"type": "interview", "transcript": transcript})

    # Pre-check lock / replay / deadline BEFORE invoking external InterviewAgent LLM.
    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related(
            "candidate", "round", "round__session", "round__session__company"
        ).get(id=attempt.id)
        state, conflict_msg = check_locked_or_idempotent(locked, clean_idem, payload_digest)
        if state == "replay":
            return JsonResponse(success_response({
                "status": "submitted",
                "submitted": True,
                "result_released": False,
                "result_email_released": False,
                "idempotent_replay": True,
                "message": "Your AI interview has been submitted and is pending human review.",
                "advisory": {
                    "human_review_required": True,
                    "auto_decision_applied": False,
                },
            }))
        if state == "conflict":
            return JsonResponse(error_response(conflict_msg), status=409)
        deadline_err = _check_attempt_deadline(locked, locked.round)
        if deadline_err is not None:
            return deadline_err
        transcript = locked.interview_transcript or []
        payload_digest = compute_submission_digest({"type": "interview", "transcript": transcript})

    agent = InterviewAgent()
    summary = agent.generate_interview_summary(
        transcript=transcript,
        job_title=sr.session.job_title,
        candidate_name=attempt.candidate.name or "Candidate"
    )

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related(
            "candidate", "round", "round__session", "round__session__company"
        ).get(id=attempt.id)
        state, conflict_msg = check_locked_or_idempotent(locked, clean_idem, payload_digest)
        if state == "replay":
            return JsonResponse(success_response({
                "status": "submitted",
                "submitted": True,
                "result_released": False,
                "result_email_released": False,
                "idempotent_replay": True,
                "message": "Your AI interview has been submitted and is pending human review.",
                "advisory": {
                    "human_review_required": True,
                    "auto_decision_applied": False,
                },
            }))
        if state == "conflict":
            return JsonResponse(error_response(conflict_msg), status=409)

        now = timezone.now()
        saved_meta = dict(locked.autosaved_payload) if isinstance(locked.autosaved_payload, dict) else {}
        saved_meta["_submission_digest"] = payload_digest

        locked.interview_score = summary.get("overall_score", 0)
        locked.interview_summary = summary.get("detailed_summary", "")
        locked.interview_recommendation = summary.get("recommendation", "")
        locked.interview_hiring_likelihood = summary.get("hiring_likelihood", "")
        locked.submitted_at = now
        locked.locked_at = now
        locked.status = "submitted"
        locked.overall_score = summary.get("overall_score", 0)
        locked.submission_idempotency_key = clean_idem
        locked.autosaved_payload = saved_meta
        locked.save()
        attempt = locked

    cand = attempt.candidate
    candidate_confirmation = {
        "status": "submitted",
        "submitted": True,
        "result_released": False,
        "result_email_released": False,
        "idempotent_replay": False,
        "message": "Your AI interview has been submitted and is pending human review.",
        "advisory": {
            "human_review_required": True,
            "auto_decision_applied": False,
        },
    }

    _emit_assessment_submitted_notification(attempt)
    _auto_finalize_proctoring_on_submit(attempt)

    # R1: Notify recruiter that candidate submitted the interview round
    try:
        cand = locked.candidate
        sess = locked.round.session
        company = sess.company
        if company and company.email:
            send_round_completed_to_recruiter(
                recruiter_email=company.email,
                company_name=company.name,
                candidate_name=cand.name,
                job_title=sess.job_title,
                round_name=locked.round.name,
                round_type=locked.round.round_type or "interview",
                score=None,
                session_id=str(sess.id),
            )
    except Exception as r1_err:
        logger.warning("R1 Interview recruiter email failed (%s)", type(r1_err).__name__)

    return JsonResponse(success_response(candidate_confirmation))


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def transcribe_audio(request):
    """
    POST /api/v1/test/transcribe-audio
    Transcribes audio using Groq Whisper API.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    sr = request.round
    if sr.round_type != "interview":
        return JsonResponse(error_response("This endpoint is only valid for interview rounds."), status=403)
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted."), status=409)
    deadline_err = _check_attempt_deadline(attempt, sr)
    if deadline_err is not None:
        return deadline_err

    audio_file = request.FILES.get("audio")
    if not audio_file:
        return JsonResponse(error_response("No audio file found"), status=400)

    groq_key = os.environ.get("GROQ_API_KEY")
    if not groq_key:
        return JsonResponse(error_response("Transcription service unavailable."), status=500)

    try:
        client = OpenAI(
            api_key=groq_key,
            base_url="https://api.groq.com/openai/v1"
        )
        file_bytes = audio_file.read()
        file_name = audio_file.name or "audio.webm"
        transcription = client.audio.transcriptions.create(
            file=(file_name, file_bytes, "audio/webm"),
            model="whisper-large-v3-turbo"
        )
        return JsonResponse(success_response({"text": transcription.text}))
    except Exception as e:
        logger.error("Audio transcription failed (%s)", type(e).__name__)
        return JsonResponse(error_response("Audio transcription failed. Please try again later."), status=500)


def _auto_finalize_proctoring_on_submit(attempt):
    """Best-effort server-side proctoring finalization when candidate submits an attempt."""
    try:
        from api.models import ProctoringRecording
        rec = ProctoringRecording.objects.filter(attempt=attempt).first()
        if not rec or rec.session_state in ("completed", "incomplete", "terminated", "withdrawn"):
            return
        from api.services.proctoring_session_service import complete_session, record_event
        try:
            record_event(attempt, rec, event_type="session_finalized", details={"auto_finalized": True})
        except Exception:
            pass
        complete_session(attempt, attempt.candidate, reason="submitted")
    except Exception as exc:
        logger.warning("Auto-finalize proctoring on submit skipped (%s)", type(exc).__name__)


@csrf_exempt
@require_test_token
def save_proctoring_flag(request):
    """
    POST /api/v1/test/proctoring-flag
    Appends proctoring flags in real-time.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    attempt = request.attempt
    if attempt.locked_at is not None or attempt.status in SUBMITTED_STATUSES:
        return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid JSON"), status=400)
        flag_type = data.get("type")
        screenshot = data.get("screenshot_base64")
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)

    if not isinstance(flag_type, str) or not flag_type.strip():
        return JsonResponse(error_response("type is required"), status=400)
    clean_flag_type = flag_type.strip()[:64]
    import re as _re
    if not _re.fullmatch(r"[a-zA-Z0-9_:-]{1,64}", clean_flag_type):
        return JsonResponse(error_response("Invalid flag type format"), status=400)

    clean_screenshot = None
    if screenshot is not None and screenshot != "":
        if (
            not isinstance(screenshot, str)
            or len(screenshot) > 512_000
            or not screenshot.startswith(("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,"))
        ):
            return JsonResponse(error_response("Invalid screenshot payload"), status=400)
        clean_screenshot = screenshot

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().get(id=attempt.id)
        if locked.locked_at is not None or locked.status in SUBMITTED_STATUSES:
            return JsonResponse(error_response("This attempt has already been submitted and is locked."), status=409)
        flags = list(locked.proctoring_flags or [])
        if len(flags) >= 200:
            return JsonResponse(error_response("Maximum proctoring flag records reached for this attempt."), status=429)
        flags.append({
            "type": clean_flag_type,
            "timestamp": timezone.now().isoformat(),
            "screenshot_path": clean_screenshot,
        })
        locked.proctoring_flags = flags
        # Recalculate proctoring score (advisory human-review signal only)
        score = max(0, 100 - (len(flags) * 10))
        locked.proctoring_score = score
        locked.save(update_fields=["proctoring_flags", "proctoring_score"])

    return JsonResponse(success_response({"proctoring_score": score, "flags_count": len(flags)}))


@csrf_exempt
@require_api_key
def upload_question_paper(request):
    """
    POST /api/v1/sessions/upload-question-paper
    Accepts multipart/form-data with 'file' (PDF/DOCX/TXT).
    Extracts MCQ questions or Coding problems using LLM and seeds them.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return JsonResponse(error_response("No file uploaded"), status=400)

        filename = os.path.basename(str(uploaded_file.name or "").replace("\\", "/")).strip()
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext not in ["pdf", "docx", "doc", "txt"]:
            return JsonResponse(error_response("Only PDF, DOCX, and TXT files are supported"), status=400)

        session_id = (request.POST.get("session_id") or "").strip() or None
        if session_id:
            try:
                sess_uuid = uuid.UUID(str(session_id))
            except (ValueError, TypeError, AttributeError):
                return JsonResponse(error_response("Invalid session ID"), status=400)
            target_session = Session.objects.filter(id=sess_uuid).first()
            if not target_session:
                return JsonResponse(error_response("Session not found"), status=404)
            if str(target_session.company_id) != str(request.company.id):
                return JsonResponse(error_response("Permission denied"), status=403)
            session_id = str(target_session.id)

        file_bytes = uploaded_file.read()
        category = request.POST.get("category", "general")
        round_type = request.POST.get("round_type", "mcq")

        from agents.mcq_paper_parser_agent import MCQPaperParserAgent
        agent = MCQPaperParserAgent()

        if round_type == "coding":
            problems = agent.extract_and_parse_coding(file_bytes, filename)
            if not problems:
                return JsonResponse(success_response({
                    "message": "No coding problems could be extracted from this file.",
                    "questions_extracted": 0,
                    "created_in_db": 0,
                    "slugs": [],
                    "preview": []
                }))
            result = agent.save_coding_to_db(problems, session_id)
            return JsonResponse(success_response({
                "message": f"Successfully extracted {len(problems)} coding problems",
                "questions_extracted": len(problems),
                "created_in_db": result["created"],
                "already_existed": result["skipped"],
                "slugs": result["slugs"],
                "preview": problems[:5]
            }))
        else:
            questions = agent.extract_and_parse(file_bytes, filename, category)
            if not questions:
                return JsonResponse(success_response({
                    "message": "No MCQ questions could be extracted from this file.",
                    "questions_extracted": 0,
                    "created_in_db": 0,
                    "ids": [],
                    "preview": []
                }))
            result = agent.save_to_db(questions, session_id)
            return JsonResponse(success_response({
                "message": f"Successfully extracted {len(questions)} MCQ questions",
                "questions_extracted": len(questions),
                "created_in_db": result["created"],
                "already_existed": result["skipped"],
                "ids": result.get("ids", []),
                "preview": questions[:5]
            }))
    except ValueError:
        return JsonResponse(error_response("Invalid file format or content."), status=400)
    except Exception as e:
        logger.error("upload_question_paper error (%s)", type(e).__name__)
        return JsonResponse(error_response("Failed to process file. Please check the file format and try again."), status=500)


@csrf_exempt
@require_test_token
@require_proctoring_prerequisites
def mock_submit(request):
    """
    POST /api/v1/test/mock-submit
    Phase 3A.2 / 3G Integrity Hardening:
    - Never trusts client-supplied score, percentage, passing, or recommendation fields.
    - Derives score server-side ONLY when MCQ answers and served questions exist.
    - Otherwise persists result as explicitly unverified with score columns left None.
    - Enforces transactional row lock, locked_at protection, deadline, and idempotency keys.
    - Never exposes unreleased scores in the candidate-facing response.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        data = json.loads(request.body or "{}")
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)
    if not isinstance(data, dict):
        return JsonResponse(error_response("Invalid request payload"), status=400)

    attempt = request.attempt
    idempotency_key = data.get("idempotency_key") or request.headers.get("Idempotency-Key")
    clean_idem = (str(idempotency_key).strip()[:128] if idempotency_key else "") or None
    client_score_supplied = any(
        k in data
        for k in (
            "score",
            "overall_score",
            "mcq_score",
            "coding_score",
            "interview_score",
            "all_passed",
            "passed_count",
            "recommendation",
            "verification_status",
            "verified",
            "authoritative_pass",
        )
    )
    answers = data.get("answers")
    digest_payload = {
        "type": "mock_submit",
        "answers": answers if isinstance(answers, dict) else None,
        "client_score_ignored": client_score_supplied,
    }
    payload_digest = compute_submission_digest(digest_payload)

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().select_related(
            "candidate", "round", "round__session"
        ).get(id=attempt.id)

        state, conflict_msg = check_locked_or_idempotent(locked, clean_idem, payload_digest)
        if state == "replay":
            saved_meta = locked.autosaved_payload if isinstance(locked.autosaved_payload, dict) else {}
            ver_status = saved_meta.get("_mock_verification_status", "unverified")
            return JsonResponse(success_response({
                "message": "Submission recorded for review.",
                "status": locked.status,
                "verified": ver_status == "server_scored_unreleased",
                "verification_status": ver_status,
                "result_released": False,
                "idempotent_replay": True,
                "advisory": {
                    "human_review_required": True,
                    "auto_decision_applied": False,
                },
            }))
        if state == "conflict":
            return JsonResponse(error_response(conflict_msg), status=409)

        deadline_err = _check_attempt_deadline(locked, locked.round)
        if deadline_err is not None:
            return deadline_err

        now = timezone.now()
        saved_meta = dict(locked.autosaved_payload) if isinstance(locked.autosaved_payload, dict) else {}
        saved_meta["_submission_digest"] = payload_digest
        saved_meta["_client_score_ignored"] = client_score_supplied

        verified = False
        verification_status = "unverified"

        if (
            locked.round.round_type == "mcq"
            and isinstance(answers, dict)
            and locked.mcq_questions_served
        ):
            served_uuids = locked.mcq_questions_served
            questions = MCQQuestion.objects.filter(id__in=served_uuids)
            correct_count = 0
            total_count = len(served_uuids)
            for q in questions:
                submitted_opt = answers.get(str(q.id))
                if submitted_opt and str(submitted_opt).strip().upper() == q.correct_option.strip().upper():
                    correct_count += 1
            derived_score = round((correct_count / total_count) * 100, 2) if total_count > 0 else 0.0
            locked.mcq_answers = answers
            locked.mcq_score = derived_score
            locked.overall_score = derived_score
            saved_meta["_mcq_correct_count"] = correct_count
            verified = True
            verification_status = "server_scored_unreleased"
        else:
            locked.overall_score = None
            locked.mcq_score = None
            locked.coding_score = None
            locked.interview_score = None
            locked.interview_recommendation = ""
            verified = False
            verification_status = "unverified"

        saved_meta["_mock_verification_status"] = verification_status
        locked.status = "submitted"
        locked.submitted_at = now
        locked.locked_at = now
        locked.submission_idempotency_key = clean_idem
        locked.autosaved_payload = saved_meta
        locked.save()

    return JsonResponse(success_response({
        "message": "Submission recorded for review.",
        "status": "submitted",
        "verified": verified,
        "verification_status": verification_status,
        "result_released": False,
        "idempotent_replay": False,
        "advisory": {
            "human_review_required": True,
            "auto_decision_applied": False,
        },
    }))


@csrf_exempt
@require_test_token
def mock_switch_round(request):
    """
    POST /api/v1/test/mock-switch-round
    Phase 3A.1 / 3G Security Containment:
    - Requires a valid recruitment assessment token (@require_test_token -> 401 unauth).
    - Rejects forged candidate_id, attempt_id, session_id (403).
    - Preserves locked/submitted attempts (409).
    - Always disabled (403) for open recruitment attempts.
    """
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)

    try:
        data = json.loads(request.body or "{}")
    except Exception:
        return JsonResponse(error_response("Invalid JSON"), status=400)
    if not isinstance(data, dict):
        return JsonResponse(error_response("Invalid request payload"), status=400)

    attempt = request.attempt

    supplied_candidate_id = data.get("candidate_id")
    supplied_attempt_id = data.get("attempt_id")
    supplied_session_id = data.get("session_id")
    if supplied_candidate_id is not None and str(supplied_candidate_id) != str(attempt.candidate_id):
        return JsonResponse(error_response("Forbidden: candidate_id does not match authenticated token"), status=403)
    if supplied_attempt_id is not None and str(supplied_attempt_id) != str(attempt.id):
        return JsonResponse(error_response("Forbidden: attempt_id does not match authenticated token"), status=403)
    if supplied_session_id is not None and str(supplied_session_id) != str(attempt.round.session_id):
        return JsonResponse(error_response("Forbidden: session_id does not match authenticated token"), status=403)

    with transaction.atomic():
        locked = ApplicantRoundAttempt.objects.select_for_update().get(id=attempt.id)
        if locked.locked_at is not None or locked.status in SUBMITTED_STATUSES:
            return JsonResponse(
                error_response("Submitted or locked recruitment attempts cannot be reset or switched."),
                status=409,
            )

    return JsonResponse(
        error_response(
            "Round switching and attempt resets are disabled for recruitment assessment tokens. "
            "Use the authenticated seeker mock portal for practice assessments."
        ),
        status=403,
    )


def execute_problem_code(problem, code, language, custom_input_raw=None, actor_key=None):
    is_custom_run = False
    if custom_input_raw is not None and custom_input_raw.strip() != "":
        is_custom_run = True
        try:
            parsed_input = json.loads(custom_input_raw)
            if not isinstance(parsed_input, dict):
                parsed_input = {"input": parsed_input}
        except Exception:
            parsed_input = {"input": custom_input_raw}

        test_cases = [{
            "input": parsed_input,
            "expected_output": None,
        }]
    else:
        test_cases = problem.test_cases

    if not test_cases:
        return False, [{"passed": False, "error": "No test cases configured."}], "", "", 0.0, 0

    func_name = None
    if problem.starter_code and isinstance(problem.starter_code, dict):
        match = re.search(r'(?:def|function)\s+([a-zA-Z0-9_]+)\s*\(', problem.starter_code.get(language, ""))
        if match:
            func_name = match.group(1)

    call_override = PROBLEM_CALL_MAPPING.get(problem.slug, {}).get(language)

    from api.services.piston_sandbox import execute_in_piston
    return execute_in_piston(
        code=code,
        language=language,
        test_cases=test_cases,
        func_name=func_name,
        call_code_override=call_override,
        is_custom_run=is_custom_run,
        actor_key=actor_key,
    )


@csrf_exempt
def seeker_mock_run_code(request):
    """
    POST /api/v1/seeker/mock-interview/run-code
    Runs candidate code for practice coding tests via external provider only.
    Local host execution fallbacks are disabled; fails closed (HTTP 503 / 429).
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)
        if len(request.body or b"") > _MAX_CODE_RUN_BODY_BYTES:
            return JsonResponse(error_response("Request payload too large."), status=400)
        try:
            data = json.loads(request.body)
            code, language, slug, custom_input = _validate_code_run_payload(data)
        except ValueError as ve:
            return JsonResponse(error_response(str(ve)), status=400)
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)

        ownership_err = _check_mock_attempt_ownership(request.seeker, data.get("attempt_id"), slug)
        if ownership_err is not None:
            return ownership_err

        problem = CodingProblem.objects.filter(slug=slug).first()
        if not problem and slug in _FALLBACK_CODING_SLUGS:
            _fallback_coding_problems("")
            problem = CodingProblem.objects.filter(slug=slug).first()

        if not problem:
            return JsonResponse(error_response("Problem not found"), status=404)

        from api.services.piston_sandbox import (
            SANDBOX_UNAVAILABLE_MSG,
            SandboxRateLimitError,
            SandboxUnavailableError,
            _is_external_execution_enabled,
        )
        if not _is_external_execution_enabled():
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
        try:
            all_passed, run_results, user_stdout, user_stderr, elapsed, memory = execute_problem_code(
                problem=problem,
                code=code,
                language=language,
                custom_input_raw=custom_input,
                actor_key=f"seeker:{request.seeker.id}",
            )
        except SandboxRateLimitError as rle:
            return JsonResponse(error_response(str(rle)), status=429)
        except SandboxUnavailableError:
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
        except ValueError as ve:
            return JsonResponse(error_response(str(ve)), status=400)
        except Exception as e:
            logger.warning("Unexpected seeker_mock_run_code error (%s)", type(e).__name__)
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)

        return JsonResponse(success_response({
            "all_passed": all_passed,
            "results": run_results,
            "user_stdout": user_stdout,
            "user_stderr": user_stderr,
            "execution_time_sec": elapsed,
            "memory_usage_kb": memory,
            "authoritative": False,
            "preview_only": True,
        }))
    return _inner(request)


def create_mock_attempt(request):
    """
    POST /api/v1/seeker/mock-interview/create
    Body: { "attempt_type": "aptitude" | "coding" | "interview" }
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)
            
        try:
            data = json.loads(request.body)
            attempt_type = data.get("attempt_type")
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)
            
        if attempt_type not in ["aptitude", "coding", "interview"]:
            return JsonResponse(error_response("Invalid attempt type"), status=400)
            
        seeker = request.seeker
        
        questions = []
        if attempt_type == "aptitude":
            # Get random MCQ questions (limit 5)
            from api.models import MCQQuestion
            mcqs = MCQQuestion.objects.all().order_by("?")[:5]
            questions = [{
                "id": str(q.id),
                "question_text": q.question_text,
                "options": q.options,
                "category": q.category,
                "correct_option": q.correct_option
            } for q in mcqs]
            if not questions:
                questions = [
                    {
                        "id": 1,
                        "question_text": "What is the time complexity of searching in a balanced Binary Search Tree?",
                        "options": ["O(1)", "O(log n)", "O(n)", "O(n log n)"],
                        "correct_option": 1,
                        "category": "Aptitude"
                    }
                ]
                
        elif attempt_type == "coding":
            # Get random Coding Problems (limit 2)
            from api.models import CodingProblem
            problems = CodingProblem.objects.all().order_by("?")[:2]
            questions = [{
                "slug": p.slug,
                "title": p.title,
                "difficulty": p.difficulty,
                "description": p.description,
                "examples": p.examples,
                "constraints": p.constraints,
                "starter_code": p.starter_code
            } for p in problems]
            
        elif attempt_type == "interview":
            # Check active resume
            if not seeker.resume_data:
                return JsonResponse(error_response("Please upload your resume before starting the AI Interview mock."), status=400)
                
            try:
                agent = InterviewAgent()
                ai_questions = agent.generate_questions(
                    job_title="Software Engineer (Mock Practice)",
                    job_description="Standard software engineering mock interview questions covering data structures, algorithms, system design, and soft skills.",
                    candidate_resume=seeker.resume_data,
                    manual_questions=[],
                    total_questions=5
                )
                questions = [{
                    "q": q.get("q"),
                    "type": q.get("type"),
                    "source": q.get("source"),
                    "expected_keywords": q.get("expected_keywords", [])
                } for q in ai_questions]
            except Exception as e:
                logger.error("Failed to generate mock interview questions (%s)", type(e).__name__)
                questions = [
                    {
                        "q": "Walk me through your most complex project and the biggest technical challenge you faced.",
                        "type": "project_general",
                        "source": "fallback",
                        "expected_keywords": []
                    },
                    {
                        "q": "How do you handle conflict or differing opinions within a software development team?",
                        "type": "behavioral",
                        "source": "fallback",
                        "expected_keywords": []
                    }
                ]
                
        from api.models import SeekerMockAttempt
        attempt = SeekerMockAttempt.objects.create(
            seeker=seeker,
            attempt_type=attempt_type,
            status="in_progress",
            questions=questions
        )
        
        return JsonResponse(success_response({
            "attempt_id": str(attempt.id),
            "attempt_type": attempt.attempt_type,
            "questions": attempt.questions,
            "status": attempt.status
        }))
    return _inner(request)


@csrf_exempt
def list_mock_attempts(request):
    """
    GET /api/v1/seeker/mock-interview/list
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "GET":
            return JsonResponse(error_response("Method not allowed"), status=405)
            
        seeker = request.seeker
        from api.models import SeekerMockAttempt
        attempts = SeekerMockAttempt.objects.filter(seeker=seeker).order_by("-created_at")
        
        data = [{
            "attempt_id": str(a.id),
            "attempt_type": a.attempt_type,
            "status": a.status,
            "score": a.score,
            "created_at": a.created_at.isoformat(),
            "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None
        } for a in attempts]
        
        return JsonResponse(success_response({"attempts": data}))
    return _inner(request)


@csrf_exempt
def get_mock_attempt(request, attempt_id):
    """
    GET /api/v1/seeker/mock-interview/<attempt_id>
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "GET":
            return JsonResponse(error_response("Method not allowed"), status=405)
            
        seeker = request.seeker
        from api.models import SeekerMockAttempt
        attempt = SeekerMockAttempt.objects.filter(id=attempt_id, seeker=seeker).first()
        if not attempt:
            return JsonResponse(error_response("Mock attempt not found"), status=404)
            
        transcript = []
        if isinstance(attempt.answers, dict) and "transcript" in attempt.answers:
            transcript = attempt.answers.get("transcript", [])

        return JsonResponse(success_response({
            "attempt_id": str(attempt.id),
            "attempt_type": attempt.attempt_type,
            "status": attempt.status,
            "score": attempt.score,
            "questions": attempt.questions,
            "answers": attempt.answers,
            "transcript": transcript,
            "feedback": attempt.feedback,
            "created_at": attempt.created_at.isoformat(),
            "submitted_at": attempt.submitted_at.isoformat() if attempt.submitted_at else None
        }))
    return _inner(request)


@csrf_exempt
def save_mock_progress(request, attempt_id):
    """
    POST /api/v1/seeker/mock-interview/<attempt_id>/progress
    Body: { "answers": {...}, "transcript": [...] }
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)
            
        seeker = request.seeker
        from api.models import SeekerMockAttempt
        attempt = SeekerMockAttempt.objects.filter(id=attempt_id, seeker=seeker).first()
        if not attempt:
            return JsonResponse(error_response("Mock attempt not found"), status=404)
            
        try:
            data = json.loads(request.body)
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid request payload"), status=400)

        try:
            answers = data.get("answers")
            transcript = data.get("transcript")

            if answers is not None:
                attempt.answers = answers
            if transcript is not None:
                if not isinstance(attempt.answers, dict):
                    attempt.answers = {}
                attempt.answers["transcript"] = transcript

            attempt.save()
            return JsonResponse(success_response({"status": "saved"}))
        except Exception as e:
            logger.warning("save_mock_progress failed (%s)", type(e).__name__)
            return JsonResponse(error_response("Failed to save mock progress."), status=400)
    return _inner(request)


@csrf_exempt
def submit_mock_attempt(request, attempt_id):
    """
    POST /api/v1/seeker/mock-interview/<attempt_id>/submit
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)
            
        seeker = request.seeker
        from api.models import SeekerMockAttempt
        try:
            data = json.loads(request.body)
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)
        if not isinstance(data, dict):
            return JsonResponse(error_response("Invalid request payload"), status=400)
        answers = data.get("answers", {})
        transcript = data.get("transcript", [])
        if not isinstance(answers, dict):
            return JsonResponse(error_response("answers must be an object"), status=400)
        if not isinstance(transcript, list):
            return JsonResponse(error_response("transcript must be a list"), status=400)

        with transaction.atomic():
            attempt = SeekerMockAttempt.objects.select_for_update().filter(id=attempt_id, seeker=seeker).first()
            if not attempt:
                return JsonResponse(error_response("Mock attempt not found"), status=404)
            if attempt.status == "submitted":
                return JsonResponse(error_response("This mock attempt has already been submitted."), status=409)

            attempt.answers = answers

            # Calculate score based on type
            score = 0.0
            feedback = {}

            if attempt.attempt_type == "aptitude":
                correct_count = 0
                total_count = len(attempt.questions)
                for i, q in enumerate(attempt.questions):
                    ans = answers.get(str(i))
                    correct_opt = q.get("correct_option")

                    is_correct = False
                    if ans is not None:
                        ans_str = str(ans).strip().upper()
                        correct_str = str(correct_opt).strip().upper()
                        if ans_str == correct_str:
                            correct_count += 1
                            is_correct = True
                        else:
                            try:
                                if int(ans) == int(correct_opt):
                                    correct_count += 1
                                    is_correct = True
                            except (ValueError, TypeError):
                                pass
                    feedback[str(i)] = {
                        "correct": is_correct,
                        "correct_option": correct_opt,
                        "selected_option": ans
                    }
                score = round((correct_count / total_count * 100) if total_count > 0 else 0.0, 2)
                attempt.score = score
                attempt.feedback = {
                    "correct_count": correct_count,
                    "total_count": total_count,
                    "question_feedback": feedback
                }

            elif attempt.attempt_type == "coding":
                # Phase 3A.2: never trust client-supplied all_passed as authoritative score.
                client_reported_passed = 0
                total_count = len(attempt.questions)
                for i, q in enumerate(attempt.questions):
                    slug = q.get("slug")
                    sub_res = answers.get(slug, {})
                    if not isinstance(sub_res, dict):
                        sub_res = {}
                    reported = bool(sub_res.get("all_passed", False))
                    if reported:
                        client_reported_passed += 1

                    feedback[slug] = {
                        "client_reported_all_passed": reported,
                        "verified": False,
                        "verification_status": "pending_verification",
                        "results": sub_res.get("results", []) if isinstance(sub_res.get("results"), list) else [],
                    }

                attempt.score = None
                attempt.feedback = {
                    "client_reported_passed_count": client_reported_passed,
                    "total_count": total_count,
                    "verified": False,
                    "verification_status": "pending_verification",
                    "problem_feedback": feedback
                }

            elif attempt.attempt_type == "interview":
                try:
                    agent = InterviewAgent()
                    summary = agent.generate_interview_summary(
                        transcript=transcript,
                        job_title="Software Engineer (Mock Practice)",
                        candidate_name=seeker.full_name or "Candidate"
                    )
                    score = summary.get("overall_score", 0.0)
                    attempt.score = score
                    attempt.feedback = summary
                    attempt.answers = {"transcript": transcript}
                except Exception as e:
                    logger.error("Failed to generate mock interview summary (%s)", type(e).__name__)
                    attempt.score = 50.0
                    attempt.feedback = {
                        "overall_score": 50.0,
                        "strengths": ["Completed mock practice session."],
                        "weaknesses": [],
                        "recommendation": "Mock evaluation fallback.",
                        "detailed_summary": "Interview completed."
                    }

            attempt.status = "submitted"
            attempt.submitted_at = timezone.now()
            attempt.save()

        return JsonResponse(success_response({
            "attempt_id": str(attempt.id),
            "status": attempt.status,
            "score": attempt.score,
            "feedback": attempt.feedback
        }))
    return _inner(request)


@csrf_exempt
def seeker_transcribe_audio(request):
    """
    POST /api/v1/seeker/mock-interview/transcribe-audio
    Transcribes audio using Groq Whisper API for seeker mock interviews.
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)

        audio_file = request.FILES.get("audio")
        if not audio_file:
            return JsonResponse(error_response("No audio file found"), status=400)

        groq_key = os.environ.get("GROQ_API_KEY")
        if not groq_key:
            return JsonResponse(error_response("Groq API key not configured"), status=500)

        try:
            import io
            client = OpenAI(
                api_key=groq_key,
                base_url="https://api.groq.com/openai/v1"
            )
            file_bytes = audio_file.read()
            file_name = audio_file.name or "audio.webm"
            transcription = client.audio.transcriptions.create(
                file=(file_name, io.BytesIO(file_bytes)),
                model="whisper-large-v3",
                response_format="text"
            )
            return JsonResponse(success_response({"text": transcription}))
        except Exception as e:
            logger.error("Audio transcription failed (%s)", type(e).__name__)
            return JsonResponse(error_response("Audio transcription failed. Please check network connectivity."), status=500)
    return _inner(request)


@csrf_exempt
def seeker_run_code(request):
    """
    POST /api/v1/seeker/mock-interview/run-code
    Runs seeker practice code against testcases.
    """
    from api.views.seeker_auth import require_seeker_jwt
    @require_seeker_jwt
    def _inner(request):
        if request.method != "POST":
            return JsonResponse(error_response("Method not allowed"), status=405)

        if len(request.body or b"") > _MAX_CODE_RUN_BODY_BYTES:
            return JsonResponse(error_response("Request payload too large."), status=400)

        try:
            data = json.loads(request.body)
            code, language, slug, custom_input_raw = _validate_code_run_payload(data)
        except ValueError as ve:
            return JsonResponse(error_response(str(ve)), status=400)
        except Exception:
            return JsonResponse(error_response("Invalid JSON"), status=400)

        ownership_err = _check_mock_attempt_ownership(request.seeker, data.get("attempt_id"), slug)
        if ownership_err is not None:
            return ownership_err

        from api.models import CodingProblem
        problem = CodingProblem.objects.filter(slug=slug).first()
        if not problem:
            return JsonResponse(error_response("Problem not found"), status=404)

        from api.services.piston_sandbox import (
            SANDBOX_UNAVAILABLE_MSG,
            SandboxRateLimitError,
            SandboxUnavailableError,
            _is_external_execution_enabled,
        )
        if not _is_external_execution_enabled():
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
        try:
            all_passed, run_results, user_stdout, user_stderr, elapsed_seconds, peak_memory_kb = execute_problem_code(
                problem,
                code,
                language,
                custom_input_raw,
                actor_key=f"seeker:{request.seeker.id}",
            )
        except SandboxRateLimitError as rle:
            return JsonResponse(error_response(str(rle)), status=429)
        except SandboxUnavailableError:
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)
        except ValueError as ve:
            return JsonResponse(error_response(str(ve)), status=400)
        except Exception as e:
            logger.warning("Unexpected seeker_run_code error (%s)", type(e).__name__)
            return JsonResponse(error_response(SANDBOX_UNAVAILABLE_MSG), status=503)

        return JsonResponse(success_response({
            "all_passed": all_passed,
            "results": run_results,
            "user_stdout": user_stdout,
            "user_stderr": user_stderr,
            "execution_time_sec": round(elapsed_seconds, 3),
            "memory_usage_kb": peak_memory_kb,
            "authoritative": False,
            "preview_only": True,
        }))
    return _inner(request)