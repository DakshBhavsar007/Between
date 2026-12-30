import os
import re
import uuid
import logging
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.static import serve
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

logger = logging.getLogger(__name__)

# Strict allowlist for publicly served branding images ONLY.
# Requires standard UUID directory + 32-hex filename (matching uuid4().hex upload naming)
# and PNG/JPEG/WEBP extension verified by magic bytes before serving.
# Private documents (offer letters, candidate resumes, seeker resumes/exports,
# candidate photos, temp parse/import files) are NEVER served unauthenticated here;
# they require GET /api/v1/documents/<doc_kind>/<record_id> with ownership auth or HMAC signature.
_UUID_HEX_PAT = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_PUBLIC_BRANDING_IMAGE_RE = re.compile(
    rf'^(companies|developers|seekers)/({_UUID_HEX_PAT})/(logo|avatar)_([0-9a-f]{{32}})\.(png|jpg|jpeg|webp)$',
    re.IGNORECASE,
)


def _svg_placeholder_response():
    svg_placeholder = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64" fill="none">
      <rect width="64" height="64" rx="32" fill="#2563EB" fill-opacity="0.1"/>
      <text x="50%" y="55%" dominant-baseline="middle" text-anchor="middle" font-family="sans-serif" font-weight="900" font-size="24" fill="#2563EB">B</text>
    </svg>"""
    resp = HttpResponse(svg_placeholder, content_type="image/svg+xml")
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


def _is_valid_entity_prefix(entity_type: str, file_prefix: str) -> bool:
    etype = entity_type.lower()
    fpref = file_prefix.lower()
    return (etype == "companies" and fpref == "logo") or (
        etype in ("developers", "seekers") and fpref == "avatar"
    )


def custom_serve_uploads(request, path, document_root=None, **kwargs):
    """Serve strictly allowlisted public branding images only; block all private files & traversal."""
    from api.services.private_documents import (
        IMAGE_EXTENSIONS,
        MAX_BRANDING_IMAGE_BYTES,
        decode_and_validate_base64_image,
        resolve_contained_path,
        validate_branding_image_bytes,
    )

    if not document_root:
        document_root = os.getenv("UPLOAD_DIR", "uploads")

    norm_rel = (path or "").replace("\\", "/").lstrip("/")
    match = _PUBLIC_BRANDING_IMAGE_RE.fullmatch(norm_rel)
    if not match:
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied. Use authenticated document endpoint."},
            status=403,
        )

    entity_type, entity_id_str, file_prefix, _file_hex, ext_name = match.groups()
    if not _is_valid_entity_prefix(entity_type, file_prefix):
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied."},
            status=403,
        )

    try:
        entity_uuid = str(uuid.UUID(entity_id_str))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied."},
            status=403,
        )

    safe_root = os.path.realpath(os.path.abspath(document_root))
    candidate_path = os.path.join(safe_root, *norm_rel.split("/"))
    if os.path.islink(candidate_path):
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied."},
            status=403,
        )

    safe_path = resolve_contained_path(norm_rel, document_root, IMAGE_EXTENSIONS)
    if not safe_path:
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied."},
            status=403,
        )

    claimed_ext = f".{ext_name.lower()}"
    if os.path.isfile(safe_path):
        try:
            file_size = os.path.getsize(safe_path)
            if file_size <= 0 or file_size > MAX_BRANDING_IMAGE_BYTES:
                return JsonResponse({"success": False, "data": None, "error": "Access denied."}, status=403)
            with open(safe_path, "rb") as fh:
                head = fh.read(16)
            if not validate_branding_image_bytes(head, claimed_ext, max_bytes=MAX_BRANDING_IMAGE_BYTES):
                return JsonResponse({"success": False, "data": None, "error": "Access denied."}, status=403)
            resp = serve(request, norm_rel, document_root=safe_root, **kwargs)
            resp["X-Content-Type-Options"] = "nosniff"
            resp["Cache-Control"] = "public, max-age=300"
            return resp
        except Exception as e:
            logger.warning("Public branding image serve failed (%s)", type(e).__name__)
            return _svg_placeholder_response()

    # Dynamic DB base64 reconstruction ONLY for strictly validated branding images
    etype_lower = entity_type.lower()
    if etype_lower == "seekers":
        try:
            from api.models import JobSeekerAccount
            seeker = JobSeekerAccount.objects.filter(id=entity_uuid).first()
            decoded = decode_and_validate_base64_image(getattr(seeker, "avatar_path", None)) if seeker else None
            if decoded is not None:
                img_bytes, mime_type = decoded
                resp = HttpResponse(img_bytes, content_type=mime_type)
                resp["X-Content-Type-Options"] = "nosniff"
                resp["Cache-Control"] = "public, max-age=300"
                return resp
        except Exception as e:
            logger.warning("Dynamic avatar serve failed (%s)", type(e).__name__)

    if etype_lower == "companies":
        try:
            from api.models import Company
            company = Company.objects.filter(id=entity_uuid).first()
            decoded = decode_and_validate_base64_image(getattr(company, "logo_path", None)) if company else None
            if decoded is not None:
                img_bytes, mime_type = decoded
                resp = HttpResponse(img_bytes, content_type=mime_type)
                resp["X-Content-Type-Options"] = "nosniff"
                resp["Cache-Control"] = "public, max-age=300"
                return resp
        except Exception as e:
            logger.warning("Dynamic company logo serve failed (%s)", type(e).__name__)

    if etype_lower == "developers":
        try:
            from api.models import DeveloperAccount
            dev = DeveloperAccount.objects.filter(id=entity_uuid).first()
            decoded = decode_and_validate_base64_image(getattr(dev, "avatar_path", None)) if dev else None
            if decoded is not None:
                img_bytes, mime_type = decoded
                resp = HttpResponse(img_bytes, content_type=mime_type)
                resp["X-Content-Type-Options"] = "nosniff"
                resp["Cache-Control"] = "public, max-age=300"
                return resp
        except Exception as e:
            logger.warning("Dynamic developer avatar serve failed (%s)", type(e).__name__)

    return _svg_placeholder_response()


def block_unauthenticated_photos(request, path="", **kwargs):
    """Candidate photos require authenticated/signed GET /api/v1/documents/candidate_photo/<id>."""
    return JsonResponse(
        {"success": False, "data": None, "error": "Access denied. Use authenticated document endpoint."},
        status=403,
    )


def health_check(request):
    return JsonResponse({
        "status": "healthy",
        "service": "Between AI Engine API",
        "timestamp": timezone.now().isoformat()
    }, status=200)


urlpatterns = [
    # Built-in Django Admin Interface
    path('admin/', admin.site.urls),

    # Health checks for UptimeRobot, Render & Load Balancers
    path('health', health_check, name='root-health'),
    path('healthz', health_check, name='root-healthz'),

    # Strict allowlist for public branding images; block all private documents & photos
    re_path(r'^uploads/(?P<path>.*)$', custom_serve_uploads),
    re_path(r'^photos/(?P<path>.*)$', block_unauthenticated_photos),

    # Route all API and authentication calls to api app
    path('', include('api.urls')),
]
