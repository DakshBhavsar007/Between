import io
import json as json_stdlib
import logging
import uuid
import pandas as pd
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.models import Session, Candidate
from api.decorators import require_api_key
from models.schemas import error_response, success_response

logger = logging.getLogger(__name__)


def _is_valid_uuid(val):
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _csv_safe(val):
    if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + val
    return val


@csrf_exempt
@require_api_key
def export_candidates(request, session_id):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)
        status = request.GET.get("status", "all")
        export_format = request.GET.get("format", "csv").lower()

        query = Candidate.objects.filter(session_id=session.id, deleted_at__isnull=True)
        if status != "all":
            query = query.filter(status=status)

        candidates = list(query)

        rows = []
        for c in candidates:
            match_details = c.match_details or {}
            norm_skills = c.normalized_skills or []
            parsed = c.raw_resume_data or {}
            parsed_data = parsed.get("parsed", {}) if isinstance(parsed, dict) else {}

            matched = ", ".join(match_details.get("matched_skills", []))
            missing = ", ".join(match_details.get("missing_skills", []))
            skills_str = ", ".join([(s.get("canonical_skill") or str(s)) if isinstance(s, dict) else str(s) for s in norm_skills]) if norm_skills else ""

            education_list = parsed_data.get("education", [])
            edu_str = ", ".join([
                f"{e.get('degree', '')} - {e.get('institution', '')}"
                for e in education_list
            ]) if education_list else ""

            cert_list = parsed_data.get("certifications", [])
            cert_str = ", ".join([
                e.get("name", "") for e in cert_list
            ]) if cert_list else ""

            rounds = c.current_round_index or 0

            rows.append({
                "Name": _csv_safe(c.name),
                "Email": _csv_safe(c.email),
                "Phone": _csv_safe(c.phone),
                "Location": _csv_safe(c.location),
                "Match Score(%)": c.match_score,
                "Recommendation": _csv_safe(c.recommendation),
                "Matched Skills": _csv_safe(matched),
                "Missing Skills": _csv_safe(missing),
                "Experience(years)": c.total_experience_years,
                "Education": _csv_safe(edu_str),
                "Certifications": _csv_safe(cert_str),
                "Status": _csv_safe(c.status),
                "Round Reached": rounds
            })

        df = pd.DataFrame(rows)

        if export_format == "json":
            return JsonResponse(success_response({
                "candidates": rows,
                "total": len(rows),
                "session_id": str(session_id)
            }))

        elif export_format == "excel":
            buffer = io.BytesIO()
            df.to_excel(buffer, index=False, engine="openpyxl", sheet_name="Candidates")
            buffer.seek(0)
            response = HttpResponse(
                buffer.getvalue(),
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
            response['Content-Disposition'] = f'attachment; filename="candidates_{session_id[:8]}.xlsx"'
            return response

        else:  # csv (default)
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = f'attachment; filename="candidates_{session_id[:8]}.csv"'
            df.to_csv(path_or_buf=response, index=False)
            return response
    except Exception as e:
        logger.error("export_candidates failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def export_report(request, session_id):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        candidates = list(Candidate.objects.filter(session_id=session.id, deleted_at__isnull=True))

        lines = []

        # Section 1: Session summary
        lines.append("=== SESSION SUMMARY ===")
        lines.append(f"Session,{_csv_safe(session.name)}")
        lines.append(f"Job Title,{_csv_safe(session.job_title)}")
        lines.append(f"Total Candidates,{len(candidates)}")

        status_counts = {}
        for c in candidates:
            status_counts[c.status] = status_counts.get(c.status, 0) + 1
        for st, cnt in status_counts.items():
            lines.append(f"{_csv_safe(st)},{cnt}")

        avg_score = 0
        scored = [c for c in candidates if c.match_score is not None]
        if scored:
            avg_score = sum(c.match_score for c in scored) / len(scored)
        lines.append(f"Average Match Score,{round(avg_score, 1)}")
        lines.append("")

        # Section 2: Per-round breakdown
        lines.append("=== PER-ROUND BREAKDOWN ===")
        lines.append("Round,Candidates")
        round_counts = {}
        for c in candidates:
            ri = c.current_round_index or 0
            round_counts[ri] = round_counts.get(ri, 0) + 1
        for ri in sorted(round_counts.keys()):
            round_name = f"Round {ri}"
            rounds_data = session.rounds or []
            if ri < len(rounds_data):
                round_name = rounds_data[ri].get("name", round_name)
            lines.append(f"{_csv_safe(round_name)},{round_counts[ri]}")
        lines.append("")

        # Section 3: Top 10 candidates
        lines.append("=== TOP 10 CANDIDATES ===")
        lines.append("Name,Email,Match Score,Recommendation,Experience(yrs),Status")
        top10 = sorted(candidates, key=lambda c: c.match_score or 0, reverse=True)[:10]
        for c in top10:
            lines.append(
                f"{_csv_safe(c.name)},{_csv_safe(c.email)},{c.match_score},{_csv_safe(c.recommendation)},"
                f"{c.total_experience_years},{_csv_safe(c.status)}"
            )

        content = "\n".join(lines)
        
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="report_{session_id[:8]}.csv"'
        response.write(content)
        return response
    except Exception as e:
        logger.error("export_report failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
