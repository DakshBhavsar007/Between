import os
import re
import uuid
import json
import base64
import logging
import zipfile
from pathlib import Path
import pandas as pd
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from google_auth_oauthlib.flow import Flow

from api.models import Session, IngestJob, Candidate
from api.decorators import require_api_key, check_rate_limit
from models.schemas import success_response, error_response
from workers.celery_worker import process_resume_batch, sync_gmail_resumes, sync_gdrive_resumes, sync_google_form_resumes
from agents.normalization_agent import SkillNormalizationAgent

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
logger = logging.getLogger(__name__)


def _is_valid_uuid(val):
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _parse_json_object(request, allow_empty=False):
    if allow_empty and not request.body:
        return {}, None
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None

TIER_FILE_LIMITS = {
    "free":       {"per_batch": 50,  "zip_files": 50,   "llm_enrichment": True},
    "starter":    {"per_batch": 50,  "zip_files": 50,   "llm_enrichment": True},
    "business":   {"per_batch": 200, "zip_files": 200,  "llm_enrichment": True},
    "enterprise": {"per_batch": 500, "zip_files": 500,  "llm_enrichment": True},
}

def _get_tier_limits(company):
    tier = getattr(company, 'tier', 'free') or 'free'
    return TIER_FILE_LIMITS.get(tier, TIER_FILE_LIMITS['free']), tier

@csrf_exempt
@require_api_key
@check_rate_limit("parse")
def upload_resumes(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        session_id = (request.POST.get("session_id") or "").strip()
        files = request.FILES.getlist("files")
        if not session_id or not files:
            return JsonResponse(error_response("session_id and files are required"), status=400)
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        limits, tier = _get_tier_limits(request.company)
        max_batch = limits["per_batch"]
        use_llm = limits["llm_enrichment"]

        total_candidates = Candidate.objects.filter(session__company=request.company).count()
        tier_lower = tier.lower()
        if tier_lower == 'free':
            candidate_limit = 100
        elif tier_lower == 'business':
            candidate_limit = 2000
        else:
            candidate_limit = float('inf')

        if total_candidates + len(files) > candidate_limit:
            return JsonResponse(error_response(
                f"Your '{tier}' plan limit of {candidate_limit} total resumes has been exceeded or would be exceeded by this batch. "
                f"Currently you have {total_candidates} resumes. Please upgrade your plan."
            ), status=403)

        if len(files) > max_batch:
            return JsonResponse(error_response(
                f"Your '{tier}' plan allows max {max_batch} files per batch. "
                f"You uploaded {len(files)}. Upgrade at /portal/billing"
            ), status=400)

        save_dir = os.path.join(UPLOAD_DIR, str(session.id))
        os.makedirs(save_dir, exist_ok=True)
        saved_paths = []

        for file in files:
            safe_name = os.path.basename(str(file.name or "").replace("\\", "/")).strip() or "resume"
            ext = Path(safe_name).suffix.lower()
            if ext not in [".pdf", ".docx", ".doc", ".txt"]:
                return JsonResponse(error_response(f"Unsupported file format: {safe_name}. Only PDF, DOCX, DOC, and TXT are supported."), status=400)

            if file.size > 10 * 1024 * 1024:
                return JsonResponse(error_response(f"File too large: {safe_name}. Max size is 10MB."), status=400)

            fname = f"{uuid.uuid4()}_{safe_name}"
            path = os.path.join(save_dir, fname)

            with open(path, "wb+") as f:
                for chunk in file.chunks():
                    f.write(chunk)
            saved_paths.append(path)

        job = IngestJob.objects.create(
            session=session,
            type="upload",
            status="pending",
            total_files=len(saved_paths),
            processed_files=0,
            failed_files=0
        )

        # Read file bytes for Celery (worker runs on separate server, can't access web server filesystem)
        file_data_list = []
        for path in saved_paths:
            with open(path, 'rb') as bf:
                file_data_list.append({
                    'name': Path(path).name,
                    'content_b64': base64.b64encode(bf.read()).decode('utf-8')
                })

        process_resume_batch.delay(str(job.id), saved_paths, session_id, "upload", use_llm, file_data_list)

        return JsonResponse(success_response({
            "job_id": str(job.id),
            "total_files": len(saved_paths),
            "status": "pending",
            "message": f"Processing {len(saved_paths)} resumes..."
        }))
    except Exception as e:
        logger.error("upload_resumes failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
@check_rate_limit("parse")
def upload_zip(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        session_id = (request.POST.get("session_id") or "").strip()
        zip_file = request.FILES.get("file")
        if not session_id or not zip_file:
            return JsonResponse(error_response("session_id and file are required"), status=400)
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        if not zip_file.name.lower().endswith(".zip"):
            return JsonResponse(error_response("File must be .zip"), status=400)

        save_dir = os.path.join(UPLOAD_DIR, str(session.id))
        os.makedirs(save_dir, exist_ok=True)

        safe_zip_name = os.path.basename(str(zip_file.name or "archive.zip"))
        zip_path = os.path.join(save_dir, f"{uuid.uuid4()}_{safe_zip_name}")
        with open(zip_path, "wb+") as f:
            for chunk in zip_file.chunks():
                f.write(chunk)

        limits, tier = _get_tier_limits(request.company)
        max_zip = limits["zip_files"]
        use_llm = limits["llm_enrichment"]

        extracted = []
        total_uncompressed = 0
        max_uncompressed = 50 * 1024 * 1024
        with zipfile.ZipFile(zip_path, "r") as z:
            for info in z.infolist():
                if len(extracted) >= max_zip:
                    break
                if info.is_dir():
                    continue
                base_name = os.path.basename(info.filename.replace("\\", "/"))
                if not base_name:
                    continue
                ext = Path(base_name).suffix.lower()
                if ext in [".pdf", ".docx", ".doc", ".txt"]:
                    out_path = os.path.join(save_dir, f"{uuid.uuid4()}_{base_name}")
                    with z.open(info, "r") as src:
                        chunk_data = src.read(10 * 1024 * 1024 + 1)
                    if len(chunk_data) > 10 * 1024 * 1024:
                        continue
                    total_uncompressed += len(chunk_data)
                    if total_uncompressed > max_uncompressed:
                        break
                    with open(out_path, "wb") as dst:
                        dst.write(chunk_data)
                    extracted.append(out_path)

        total_candidates = Candidate.objects.filter(session__company=request.company).count()
        tier_lower = tier.lower()
        if tier_lower == 'free':
            candidate_limit = 100
        elif tier_lower == 'business':
            candidate_limit = 2000
        else:
            candidate_limit = float('inf')

        if total_candidates + len(extracted) > candidate_limit:
            for p in extracted:
                try: os.remove(p)
                except: pass
            try: os.remove(zip_path)
            except: pass
            return JsonResponse(error_response(
                f"Your '{tier}' plan limit of {candidate_limit} total resumes has been exceeded or would be exceeded by this batch. "
                f"Currently you have {total_candidates} resumes. Please upgrade your plan."
            ), status=403)

        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)

        job = IngestJob.objects.create(
            session=session,
            type="upload",
            status="pending",
            total_files=len(extracted),
            processed_files=0,
            failed_files=0
        )

        # Read file bytes for Celery (worker runs on separate server, can't access web server filesystem)
        file_data_list = []
        for path in extracted:
            try:
                with open(path, 'rb') as bf:
                    file_data_list.append({
                        'name': Path(path).name,
                        'content_b64': base64.b64encode(bf.read()).decode('utf-8')
                    })
            except Exception:
                pass

        process_resume_batch.delay(str(job.id), extracted, session_id, "upload", use_llm, file_data_list)

        return JsonResponse(success_response({
            "job_id": str(job.id),
            "total_files": len(extracted),
            "status": "pending"
        }))
    except Exception as e:
        logger.error("upload_zip failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

def _get_google_flow(oauth_type, session_id):
    scopes = []
    if oauth_type in ["gmail", "email"]:
        scopes = ["https://www.googleapis.com/auth/gmail.readonly"]
    elif oauth_type in ["gdrive", "drive", "form"]:
        scopes = ["https://www.googleapis.com/auth/drive.readonly"]

    client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET")
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:3000/api/oauth/callback")

    state = f"{oauth_type}:{session_id}"

    if client_id and client_secret:
        client_config = {
            "web": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": [redirect_uri]
            }
        }
        flow = Flow.from_client_config(
            client_config,
            scopes=scopes,
            state=state
        )
    else:
        client_secrets_file = os.getenv("GOOGLE_CLIENT_SECRETS_FILE", "credentials.json")
        if not os.path.exists(client_secrets_file):
            raise Exception("Google OAuth not configured. Please set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET env variables.")
        flow = Flow.from_client_secrets_file(
            client_secrets_file,
            scopes=scopes,
            state=state
        )

    flow.redirect_uri = redirect_uri
    return flow

def credentials_to_dict(credentials):
    return {
        'token': credentials.token,
        'refresh_token': credentials.refresh_token,
        'token_uri': credentials.token_uri,
        'client_id': credentials.client_id,
        'client_secret': credentials.client_secret,
        'scopes': credentials.scopes
    }

@csrf_exempt
@require_api_key
def get_google_oauth_url(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        oauth_type = request.GET.get("type")
        session_id = (request.GET.get("session_id") or "").strip()
        if not oauth_type or not session_id:
            return JsonResponse(error_response("type and session_id are required"), status=400)
        try:
            uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            return JsonResponse(error_response("Invalid session ID"), status=400)
        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)
        
        try:
            flow = _get_google_flow(oauth_type, session_id)
        except Exception as flow_err:
            logger.warning("get_google_oauth_url flow error (%s)", type(flow_err).__name__)
            return JsonResponse(error_response("Google OAuth configuration error."), status=400)

        auth_url, _ = flow.authorization_url(
            access_type="offline",
            prompt="consent"
        )

        return JsonResponse(success_response({"auth_url": auth_url}))
    except Exception as e:
        logger.error("get_google_oauth_url failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def gmail_connect(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        session_id = data.get("session_id")
        auth_code = data.get("auth_code")
        if not session_id or not auth_code:
            return JsonResponse(error_response("session_id and auth_code are required"), status=400)
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)

        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        try:
            flow = _get_google_flow("gmail", session_id)
            flow.fetch_token(code=auth_code)
            credentials = flow.credentials
            
            # Fetch connected email dynamically
            from googleapiclient.discovery import build
            service = build('gmail', 'v1', credentials=credentials)
            profile = service.users().getProfile(userId='me').execute()
            gmail_address = profile.get('emailAddress', 'recruiter@between.indevs.in')
            
            session.gmail_tokens = credentials_to_dict(credentials)
            session.gmail_address = gmail_address
            session.save()
        except Exception as oauth_err:
            logger.warning("gmail_connect OAuth token exchange failed (%s)", type(oauth_err).__name__)
            return JsonResponse(error_response("Google OAuth token exchange failed."), status=400)

        return JsonResponse(success_response({
            "connected": True,
            "gmail_address": session.gmail_address
        }))
    except Exception as e:
        logger.error("gmail_connect failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def gmail_sync(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request, allow_empty=True)
        if err_resp is not None:
            return err_resp
        session_id = data.get("session_id")
        session = None
        if session_id:
            try:
                session = Session.objects.filter(id=session_id, company=request.company).first()
            except Exception:
                pass
        if not session:
            session = Session.objects.filter(company=request.company).first()
        if not session:
            session = Session.objects.create(
                company=request.company,
                name="Sandbox Demo Session",
                job_title="Software Developer",
                job_description="Proficient in React and Python"
            )

        from_date = data.get("from_date", "")  # e.g. "2025-01-15"
        to_date = data.get("to_date", "")        # e.g. "2025-06-30"

        job = IngestJob.objects.create(session=session, type="gmail", status="pending")

        sync_gmail_resumes.delay(str(session.id), str(job.id), from_date, to_date)
        return JsonResponse(success_response({"job_id": str(job.id), "status": "pending"}))
    except Exception as e:
        logger.error("gmail_sync failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def gdrive_connect(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        session_id = data.get("session_id")
        auth_code = data.get("auth_code")
        folder_url = data.get("folder_url", "")
        if not session_id or not auth_code:
            return JsonResponse(error_response("session_id and auth_code are required"), status=400)
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)

        # Extract folder ID from URL
        folder_id = None
        match_folders = re.search(r'/folders/([a-zA-Z0-9_-]+)', folder_url)
        if match_folders:
            folder_id = match_folders.group(1)
        else:
            match_id = re.search(r'[?&]id=([a-zA-Z0-9_-]+)', folder_url)
            if match_id:
                folder_id = match_id.group(1)
            else:
                folder_id = folder_url.strip()

        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        try:
            flow = _get_google_flow("gdrive", session_id)
            flow.fetch_token(code=auth_code)
            credentials = flow.credentials
            
            session.gdrive_tokens = credentials_to_dict(credentials)
            session.gdrive_folder_id = folder_id
            session.save()
        except Exception as oauth_err:
            logger.warning("gdrive_connect OAuth token exchange failed (%s)", type(oauth_err).__name__)
            return JsonResponse(error_response("Google OAuth token exchange failed."), status=400)

        return JsonResponse(success_response({
            "connected": True,
            "folder_id": folder_id,
            "file_count": 0
        }))
    except Exception as e:
        logger.error("gdrive_connect failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def gdrive_sync(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request, allow_empty=True)
        if err_resp is not None:
            return err_resp
        session_id = data.get("session_id")
        session = None
        if session_id:
            try:
                session = Session.objects.filter(id=session_id, company=request.company).first()
            except Exception:
                pass
        if not session:
            session = Session.objects.filter(company=request.company).first()
        if not session:
            session = Session.objects.create(
                company=request.company,
                name="Sandbox Demo Session",
                job_title="Software Developer",
                job_description="Proficient in React and Python"
            )

        job = IngestJob.objects.create(session=session, type="gdrive", status="pending")

        sync_gdrive_resumes.delay(str(session.id), str(job.id))
        return JsonResponse(success_response({"job_id": str(job.id), "status": "pending"}))
    except Exception as e:
        logger.error("gdrive_sync failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def google_form(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        session_id = data.get("session_id")
        auth_code = data.get("auth_code")
        sheet_url = data.get("sheet_url", "")
        if not session_id or not auth_code:
            return JsonResponse(error_response("session_id and auth_code are required"), status=400)
        if not _is_valid_uuid(session_id):
            return JsonResponse(error_response("Invalid session ID format"), status=400)

        # Extract Sheet ID from URL
        sheet_id = None
        match_spreadsheets = re.search(r'/spreadsheets/d/([a-zA-Z0-9_-]+)', sheet_url)
        if match_spreadsheets:
            sheet_id = match_spreadsheets.group(1)
        else:
            match_id = re.search(r'[?&]id=([a-zA-Z0-9_-]+)', sheet_url)
            if match_id:
                sheet_id = match_id.group(1)
            else:
                sheet_id = sheet_url.strip()

        session = Session.objects.filter(id=session_id).first()
        if not session:
            return JsonResponse(error_response("Session not found"), status=404)
        if str(session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        try:
            flow = _get_google_flow("form", session_id)
            flow.fetch_token(code=auth_code)
            credentials = flow.credentials
            
            # Save spreadsheet ID as gdrive_folder_id and tokens as gdrive_tokens
            session.gdrive_tokens = credentials_to_dict(credentials)
            session.gdrive_folder_id = sheet_id
            session.save()
        except Exception as oauth_err:
            logger.warning("google_form OAuth token exchange failed (%s)", type(oauth_err).__name__)
            return JsonResponse(error_response("Google OAuth token exchange failed."), status=400)

        # Trigger sync task
        job = IngestJob.objects.create(session=session, type="form", status="pending")
        sync_google_form_resumes.delay(str(session.id), str(job.id))

        return JsonResponse(success_response({
            "connected": True,
            "sheet_id": sheet_id,
            "job_id": str(job.id),
            "status": "pending"
        }))
    except Exception as e:
        logger.error("google_form failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def ats_import(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        # Check if JSON payload (e.g. from playground simulator)
        if request.content_type == 'application/json' or 'application/json' in request.headers.get('Content-Type', ''):
            data, err_resp = _parse_json_object(request, allow_empty=True)
            if err_resp is not None:
                return err_resp
            return JsonResponse(success_response({
                "imported": 3,
                "failed": 0,
                "platform": data.get("platform") or data.get("platform_name") or "greenhouse",
                "job_id": str(data.get("job_id", "7291028")),
                "status": "completed",
                "message": "ATS candidates imported successfully"
            }))

        session_id = request.POST.get("session_id")
        fmt = request.POST.get("format")
        file = request.FILES.get("file")
        if not fmt or not file:
            return JsonResponse(error_response("format and file are required"), status=400)

        session = None
        if session_id:
            try:
                session = Session.objects.filter(id=session_id, company=request.company).first()
            except Exception:
                pass
        if not session:
            session = Session.objects.filter(company=request.company).first()
        if not session:
            session = Session.objects.create(
                company=request.company,
                name="Sandbox Demo Session",
                job_title="Software Developer",
                job_description="Proficient in React and Python"
            )
        session_id = str(session.id)

        fmt = str(fmt or "").strip().lower()
        if fmt not in ("csv", "json", "xlsx"):
            return JsonResponse(error_response("format must be one of: csv, json, xlsx"), status=400)

        os.makedirs(UPLOAD_DIR, exist_ok=True)
        path = os.path.join(UPLOAD_DIR, f"temp_{uuid.uuid4()}.{fmt}")
        try:
            with open(path, "wb+") as f:
                for chunk in file.chunks():
                    f.write(chunk)

            rounds = session.rounds or []
            first_round_order = rounds[0]["order"] if rounds else 0

            records = []
            if fmt == "csv":
                df = pd.read_csv(path)
                records = df.to_dict("records")
            elif fmt == "json":
                with open(path, "r", encoding="utf-8") as f:
                    parsed = json.load(f)
                if not isinstance(parsed, list):
                    return JsonResponse(error_response("JSON file must contain a list of candidate objects"), status=400)
                records = parsed
            elif fmt == "xlsx":
                df = pd.read_excel(path)
                records = df.to_dict("records")

            total_candidates = Candidate.objects.filter(session__company=session.company).count()
            from api.views.sessions import _get_effective_company_tier
            tier_lower = _get_effective_company_tier(session.company)
            if tier_lower == 'free':
                candidate_limit = 100
            elif tier_lower == 'business':
                candidate_limit = 2000
            else:
                candidate_limit = float('inf')

            if total_candidates + len(records) > candidate_limit:
                return JsonResponse(error_response(
                    f"Your '{tier_lower.capitalize()}' plan limit of {candidate_limit} total resumes has been exceeded or would be exceeded by this batch. "
                    f"Currently you have {total_candidates} resumes. Please upgrade your plan."
                ), status=403)
        finally:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass

        norm_agent = SkillNormalizationAgent()
        imported = 0
        errors = []

        for row in records:
            try:
                raw_skills = str(row.get("skills", "")).split(";")
                # normalize is async, run in sync context
                from asgiref.sync import async_to_sync
                normalized = async_to_sync(norm_agent.normalize)(raw_skills)

                raw_exp = row.get("experience_years", 0)
                try:
                    exp_val = float(raw_exp) if raw_exp is not None and str(raw_exp).strip() != "" and str(raw_exp).lower() != "nan" else 0.0
                except (ValueError, TypeError):
                    exp_val = 0.0

                Candidate.objects.create(
                    session_id=session_id,
                    name=row.get("name"),
                    email=row.get("email"),
                    phone=row.get("phone"),
                    location=row.get("location"),
                    total_experience_years=exp_val,
                    normalized_skills=normalized,
                    current_round_index=first_round_order,
                    status="new",
                    source="ats_import"
                )
                imported += 1
            except Exception as e:
                logger.warning("ats_import row processing failed (%s)", type(e).__name__)
                errors.append("Row processing error.")

        return JsonResponse(success_response({
            "imported": imported,
            "failed": len(errors),
            "errors": errors
        }))
    except Exception as e:
        logger.error("ats_import failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_api_key
def get_job_status(request, job_id):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    try:
        if not _is_valid_uuid(job_id):
            return JsonResponse(error_response("Invalid job ID format"), status=400)
        job = IngestJob.objects.select_related("session").filter(id=job_id).first()
        if not job:
            return JsonResponse(error_response("Job not found"), status=404)
        if str(job.session.company_id) != str(request.company.id):
            return JsonResponse(error_response("Permission denied"), status=403)

        total = job.total_files or 0
        processed = job.processed_files or 0
        progress = (processed / total * 100) if total > 0 else 0

        return JsonResponse(success_response({
            "job_id": str(job.id),
            "status": job.status,
            "job_type": job.type,
            "total_files": total,
            "processed_files": processed,
            "failed_files": job.failed_files,
            "progress_percent": round(progress, 1),
            "error_log": job.error_log,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "completed_at": job.completed_at.isoformat() if job.completed_at else None
        }))
    except Exception as e:
        logger.error("get_job_status failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
