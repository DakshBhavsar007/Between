import os
import re
import base64
import logging
from django.contrib import admin
from django.urls import path, include, re_path
from django.views.static import serve
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

logger = logging.getLogger(__name__)

# Strict allowlist for publicly served branding images ONLY.
# Private documents (offer letters, candidate resumes, seeker resumes/exports,
# candidate photos, temp parse/import files) are NEVER served unauthenticated here;
# they require GET /api/v1/documents/<doc_kind>/<record_id> with ownership auth or HMAC signature.
_PUBLIC_BRANDING_IMAGE_RE = re.compile(
    r'^(?:companies/[a-f0-9-]+/logo_[a-f0-9]+|developers/[a-f0-9-]+/avatar_[a-f0-9]+|seekers/[a-f0-9-]+/avatar_[a-f0-9]+)\.(?:png|jpg|jpeg|webp)$',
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


def custom_serve_uploads(request, path, document_root=None, **kwargs):
    """Serve strictly allowlisted public branding images only; block all private files & traversal."""
    from api.services.private_documents import IMAGE_EXTENSIONS, resolve_contained_path

    if not document_root:
        document_root = os.getenv("UPLOAD_DIR", "uploads")

    norm_rel = (path or "").replace("\\", "/").lstrip("/")
    if not _PUBLIC_BRANDING_IMAGE_RE.fullmatch(norm_rel):
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied. Use authenticated document endpoint."},
            status=403,
        )

    safe_path = resolve_contained_path(norm_rel, document_root, IMAGE_EXTENSIONS)
    if not safe_path:
        return JsonResponse(
            {"success": False, "data": None, "error": "Access denied."},
            status=403,
        )

    if os.path.isfile(safe_path):
        try:
            resp = serve(request, norm_rel, document_root=os.path.realpath(os.path.abspath(document_root)), **kwargs)
            resp["X-Content-Type-Options"] = "nosniff"
            return resp
        except Exception as e:
            logger.warning("Public branding image serve failed (%s)", type(e).__name__)
            return _svg_placeholder_response()

    # Dynamic DB base64 reconstruction ONLY for allowlisted company logo / seeker avatar paths
    match_seeker_img = re.match(r'^seekers/([a-f0-9-]+)/avatar_[a-f0-9]+\.(?:png|jpg|jpeg|webp)$', norm_rel, re.IGNORECASE)
    if match_seeker_img:
        try:
            from api.models import JobSeekerAccount
            seeker = JobSeekerAccount.objects.filter(id=match_seeker_img.group(1)).first()
            if seeker and seeker.avatar_path and seeker.avatar_path.startswith("data:image/"):
                header, b64_data = seeker.avatar_path.split(";base64,", 1)
                mime_type = header.replace("data:", "").strip().lower()
                if mime_type in ("image/png", "image/jpeg", "image/webp"):
                    resp = HttpResponse(base64.b64decode(b64_data), content_type=mime_type)
                    resp["X-Content-Type-Options"] = "nosniff"
                    return resp
        except Exception as e:
            logger.warning("Dynamic avatar serve failed (%s)", type(e).__name__)

    match_company_img = re.match(r'^companies/([a-f0-9-]+)/logo_[a-f0-9]+\.(?:png|jpg|jpeg|webp)$', norm_rel, re.IGNORECASE)
    if match_company_img:
        try:
            from api.models import Company
            company = Company.objects.filter(id=match_company_img.group(1)).first()
            if company and company.logo_path and company.logo_path.startswith("data:image/"):
                header, b64_data = company.logo_path.split(";base64,", 1)
                mime_type = header.replace("data:", "").strip().lower()
                if mime_type in ("image/png", "image/jpeg", "image/webp"):
                    resp = HttpResponse(base64.b64decode(b64_data), content_type=mime_type)
                    resp["X-Content-Type-Options"] = "nosniff"
                    return resp
        except Exception as e:
            logger.warning("Dynamic company logo serve failed (%s)", type(e).__name__)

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
    re_path(r'^uploads/(?P<path>.*)$', custom_serve_uploads, {'document_root': os.getenv("UPLOAD_DIR", "uploads")}),
    re_path(r'^photos/(?P<path>.*)$', block_unauthenticated_photos),

    # Route all API and authentication calls to api app
    path('', include('api.urls')),
]
