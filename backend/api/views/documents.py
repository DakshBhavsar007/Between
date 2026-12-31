"""
Authenticated & short-lived signed-URL serving endpoint for private documents.

Route: GET /api/v1/documents/<doc_kind>/<record_id>[?exp=<ts>&sig=<hmac>]

Security guarantees:
- Requires EITHER a valid non-expired HMAC signature scoped to (doc_kind, record_id)
  OR live authenticated credentials (seeker JWT, recruiter JWT, secret API key, or
  admin JWT) with Redis JWT revocation checked fail-closed (503 on outage).
- Enforces strict record ownership (owner seeker, owner session company, or admin).
- Public API keys (`public_key`) are never accepted.
- Enforces strict `os.path.realpath()` containment inside UPLOAD_DIR / PHOTO_DIR.
- Never leaks physical server paths or internal exception details.
- Never serves `.svg` or arbitrary executable/HTML files; adds `nosniff` and `no-store`.
"""

import logging
import os
import uuid

from django.http import FileResponse, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from jose import JWTError, jwt

from api import decorators as _decorators
from api.models import (
    Candidate,
    Company,
    JobApplication,
    JobSeekerAccount,
    ResumeDraft,
)
from api.services.private_documents import (
    ALLOWED_DOC_KINDS,
    DOC_EXTENSIONS,
    IMAGE_EXTENSIONS,
    OFFER_LETTER_EXTENSIONS,
    get_safe_content_type,
    resolve_contained_path,
    sanitize_download_filename,
    verify_signed_document_token,
)
from models.schemas import error_response

logger = logging.getLogger(__name__)


def _extract_bearer_token(request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        tok = auth_header.split(" ", 1)[1].strip()
        if tok and tok not in ("undefined", "null"):
            return tok
    return ""


def _resolve_actor(request):
    """Resolve authenticated actor strictly from headers (no query-string JWTs).

    Returns (actor_dict, error_response_or_None).
    actor_dict keys: kind in {"admin", "recruiter", "seeker"}, id (str or None).
    """
    # 1. Secret API Key (never public_key)
    x_api_key = request.headers.get("X-API-Key", "")
    if x_api_key:
        if _decorators.verify_api_key_helper(request, allow_embed_widget=False):
            company = getattr(request, "company", None)
            if company and getattr(company, "id", None):
                return {"kind": "recruiter", "id": str(company.id)}, None
        unavailable = getattr(request, "_auth_unavailable_response", None)
        if unavailable is not None:
            return None, unavailable
        return None, JsonResponse(error_response("Invalid or missing authentication"), status=401)

    # 2. Bearer JWT (admin, recruiter, or seeker) with fail-closed revocation check
    token = _extract_bearer_token(request)
    if not token:
        return None, JsonResponse(error_response("Authentication required"), status=401)

    blocked, bl_resp = _decorators.check_token_blacklist(token)
    if blocked:
        return None, bl_resp

    try:
        payload = jwt.decode(
            token,
            _decorators.JWT_SECRET,
            algorithms=[_decorators.JWT_ALGORITHM],
        )
    except JWTError:
        return None, JsonResponse(error_response("Invalid or expired token"), status=401)

    if payload.get("scope") == "embed_widget" or payload.get("purpose") or payload.get("token_type") == "portal_assessment_launch":
        return None, JsonResponse(error_response("Token cannot access private documents"), status=403)

    if payload.get("is_admin"):
        admin_role = str(payload.get("role") or "").strip().lower()
        if admin_role not in ("super_admin", "admin", "hiring_manager", "reviewer"):
            return None, JsonResponse(error_response("Insufficient admin privileges for private documents"), status=403)
        return {"kind": "admin", "id": payload.get("email"), "role": admin_role}, None

    company_id = payload.get("company_id")
    if company_id:
        company = Company.objects.filter(id=company_id, is_active=True).first()
        if not company:
            return None, JsonResponse(error_response("Company not found or inactive"), status=401)
        if getattr(company, "is_banned", False):
            return None, JsonResponse(error_response("Account is banned"), status=403)
        return {"kind": "recruiter", "id": str(company.id)}, None

    seeker_id = payload.get("seeker_id")
    if seeker_id:
        seeker = JobSeekerAccount.objects.filter(id=seeker_id, is_active=True).first()
        if not seeker:
            return None, JsonResponse(error_response("Account not found"), status=401)
        if getattr(seeker, "is_banned", False):
            return None, JsonResponse(error_response("Account is banned"), status=403)
        return {"kind": "seeker", "id": str(seeker.id)}, None

    return None, JsonResponse(error_response("Invalid token payload"), status=401)


def _authorize_record(doc_kind: str, record_id: str, actor: dict | None):
    """Fetch target record and check ownership if actor-authenticated.

    Returns (record_meta, error_response_or_None).
    record_meta keys: raw_path, root_dir, exts, fallback_name, regen_fn, inline.
    """
    upload_root = os.getenv("UPLOAD_DIR", "uploads")
    photo_root = os.getenv("PHOTO_DIR", "photos")

    if doc_kind == "offer_letter":
        app = JobApplication.objects.select_related("session", "candidate").filter(id=record_id).first()
        if not app:
            return None, JsonResponse(error_response("Document not found"), status=404)
        if actor is not None:
            ok = (
                actor["kind"] == "admin"
                or (actor["kind"] == "seeker" and str(app.seeker_id) == actor["id"])
                or (actor["kind"] == "recruiter" and app.session_id and app.session is not None and str(app.session.company_id) == actor["id"])
            )
            if not ok:
                return None, JsonResponse(error_response("Permission denied"), status=403)
        if not app.offer_letter_path:
            return None, JsonResponse(error_response("Document not found"), status=404)
        return {
            "raw_path": app.offer_letter_path,
            "root_dir": upload_root,
            "exts": OFFER_LETTER_EXTENSIONS,
            "fallback_name": "offer_letter.pdf",
            "regen_fn": None,
            "inline": False,
        }, None

    if doc_kind in ("candidate_resume", "candidate_photo"):
        cand = Candidate.objects.select_related("session").filter(id=record_id, deleted_at__isnull=True).first()
        if not cand:
            return None, JsonResponse(error_response("Document not found"), status=404)
        if actor is not None:
            ok = (
                actor["kind"] == "admin"
                or (actor["kind"] == "recruiter" and str(cand.session.company_id) == actor["id"])
                or (actor["kind"] == "seeker" and cand.seeker_id and str(cand.seeker_id) == actor["id"])
            )
            if not ok:
                return None, JsonResponse(error_response("Permission denied"), status=403)
        if doc_kind == "candidate_photo":
            if not cand.resume_photo_path:
                return None, JsonResponse(error_response("Document not found"), status=404)
            return {
                "raw_path": cand.resume_photo_path,
                "root_dir": photo_root,
                "exts": IMAGE_EXTENSIONS,
                "fallback_name": "candidate_photo.png",
                "regen_fn": None,
                "inline": True,
            }, None

        if not cand.resume_file_path:
            return None, JsonResponse(error_response("Document not found"), status=404)

        def _regen_candidate_pdf(target_path: str):
            raw_data = cand.raw_resume_data
            parsed_data = raw_data.get("parsed", raw_data) if isinstance(raw_data, dict) else None
            if parsed_data and target_path.lower().endswith(".pdf"):
                from agents.resume_pdf_renderer import render_resume_pdf
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                render_resume_pdf(parsed_data, target_path)

        return {
            "raw_path": cand.resume_file_path,
            "root_dir": upload_root,
            "exts": DOC_EXTENSIONS,
            "fallback_name": "resume.pdf",
            "regen_fn": _regen_candidate_pdf,
            "inline": False,
        }, None

    if doc_kind == "seeker_resume":
        seeker = JobSeekerAccount.objects.filter(id=record_id, is_active=True).first()
        if not seeker:
            return None, JsonResponse(error_response("Document not found"), status=404)
        if actor is not None:
            ok = actor["kind"] == "admin" or (actor["kind"] == "seeker" and str(seeker.id) == actor["id"])
            if not ok:
                return None, JsonResponse(error_response("Permission denied"), status=403)
        if not seeker.resume_file_path:
            return None, JsonResponse(error_response("Document not found"), status=404)

        def _regen_seeker_pdf(target_path: str):
            content = None
            if seeker.active_resume_draft and seeker.active_resume_draft.content:
                content = seeker.active_resume_draft.content
            elif seeker.resume_data:
                content = seeker.resume_data
            if content and target_path.lower().endswith(".pdf"):
                from agents.resume_pdf_renderer import render_resume_pdf
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                render_resume_pdf(content, target_path)

        return {
            "raw_path": seeker.resume_file_path,
            "root_dir": upload_root,
            "exts": DOC_EXTENSIONS,
            "fallback_name": "resume.pdf",
            "regen_fn": _regen_seeker_pdf,
            "inline": False,
        }, None

    if doc_kind == "seeker_export":
        draft = ResumeDraft.objects.filter(id=record_id).first()
        if not draft:
            return None, JsonResponse(error_response("Document not found"), status=404)
        if actor is not None:
            ok = actor["kind"] == "admin" or (actor["kind"] == "seeker" and str(draft.seeker_id) == actor["id"])
            if not ok:
                return None, JsonResponse(error_response("Permission denied"), status=403)
        expected_rel = os.path.join("seekers", str(draft.seeker_id), "exports", f"{draft.id}_export.pdf")

        def _regen_export_pdf(target_path: str):
            if draft.content and target_path.lower().endswith(".pdf"):
                from agents.resume_pdf_renderer import render_resume_pdf
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                render_resume_pdf(draft.content, target_path)

        return {
            "raw_path": expected_rel,
            "root_dir": upload_root,
            "exts": frozenset({".pdf"}),
            "fallback_name": "resume_export.pdf",
            "regen_fn": _regen_export_pdf,
            "inline": False,
        }, None

    return None, JsonResponse(error_response("Document not found"), status=404)


@csrf_exempt
def serve_private_document(request, doc_kind: str, record_id: str):
    """GET /api/v1/documents/<doc_kind>/<record_id>[?exp=<ts>&sig=<hmac>]"""
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    if doc_kind not in ALLOWED_DOC_KINDS:
        return JsonResponse(error_response("Document not found"), status=404)
    try:
        norm_id = str(uuid.UUID(str(record_id)))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(error_response("Invalid document ID"), status=400)

    exp_raw = request.GET.get("exp")
    sig_raw = request.GET.get("sig")
    actor = None

    if exp_raw is not None or sig_raw is not None:
        valid, reason = verify_signed_document_token(doc_kind, norm_id, exp_raw, sig_raw)
        if not valid:
            msg = "Document link has expired." if reason == "expired" else "Invalid document link."
            return JsonResponse(error_response(msg), status=403)
    else:
        actor, auth_err = _resolve_actor(request)
        if auth_err is not None:
            return auth_err

    try:
        meta, err_resp = _authorize_record(doc_kind, norm_id, actor)
        if err_resp is not None:
            return err_resp

        safe_path = resolve_contained_path(meta["raw_path"], meta["root_dir"], meta["exts"])
        if not safe_path:
            return JsonResponse(error_response("Document not found"), status=404)

        if not os.path.isfile(safe_path) and meta["regen_fn"] is not None:
            try:
                meta["regen_fn"](safe_path)
            except Exception as exc:
                logger.warning("Private document regeneration failed (%s)", type(exc).__name__)

        if not os.path.isfile(safe_path):
            return JsonResponse(error_response("Document not found"), status=404)

        ext = os.path.splitext(safe_path)[1].lower()
        content_type = get_safe_content_type(safe_path)
        filename = sanitize_download_filename(safe_path, meta["fallback_name"])

        response = FileResponse(open(safe_path, "rb"), content_type=content_type)
        disposition = "inline" if (meta["inline"] or ext == ".pdf") else "attachment"
        response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response
    except Exception as exc:
        logger.error("serve_private_document failed (%s)", type(exc).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
