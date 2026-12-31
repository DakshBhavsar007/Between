import sys
from types import ModuleType

# Polyfill/mock pkg_resources to prevent AttributeError in Python 3.12+ environments (e.g. for razorpay)
try:
    import pkg_resources
    if not hasattr(pkg_resources, 'require'):
        class MockRequirement:
            version = "1.4.1"
        def _mock_require(name):
            return [MockRequirement()]
        pkg_resources.require = _mock_require
    if not hasattr(pkg_resources, 'get_distribution'):
        class MockDist:
            version = "1.4.1"
        def _mock_get_dist(name):
            return MockDist()
        pkg_resources.get_distribution = _mock_get_dist
except Exception:
    class DistributionNotFound(Exception):
        pass

    class MockRequirement:
        version = "1.4.1"

    class MockDistribution:
        def __init__(self):
            self.version = "1.4.1"

    class MockPkgResources(ModuleType):
        def __init__(self, name):
            super().__init__(name)
            self.DistributionNotFound = DistributionNotFound

        def get_distribution(self, name):
            return MockDistribution()

        def require(self, name):
            return [MockRequirement()]

    mock_pkg = MockPkgResources("pkg_resources")
    sys.modules["pkg_resources"] = mock_pkg

import os
from pathlib import Path
import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("JWT_SECRET")
if not SECRET_KEY or not SECRET_KEY.strip():
    raise ValueError(
        "Critical Error: Required environment variable 'JWT_SECRET' is missing, empty, or whitespace-only. "
        "The application cannot start without this variable. Please set it in your .env file."
    )

# Validate critical environment variables at startup
CRITICAL_VARS = ["DATABASE_URL", "JWT_SECRET"]
# Ensure LLM API Keys are present
if not os.getenv("GEMINI_API_KEY") and not os.getenv("GEMINI_API_KEYS") and not os.getenv("OPENAI_API_KEY"):
    raise ValueError(
        "Critical Error: Missing required LLM API keys. "
        "Please configure GEMINI_API_KEY, GEMINI_API_KEYS, or OPENAI_API_KEY in your .env file."
    )

for var in CRITICAL_VARS:
    if not os.getenv(var):
        raise ValueError(
            f"Critical Error: Required environment variable '{var}' is not configured. "
            f"The application cannot start without this variable. Please set it in your .env file."
        )

DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1")

# Fail closed in production when JWT_SECRET is weaker than 32 bytes.
if not DEBUG and len(SECRET_KEY.encode("utf-8")) < 32:
    raise ValueError(
        "Critical Error: 'JWT_SECRET' must be at least 32 bytes in production (DEBUG=False)."
    )

_raw_allowed_hosts = os.getenv("ALLOWED_HOSTS", "").strip()
if _raw_allowed_hosts:
    ALLOWED_HOSTS = [h.strip() for h in _raw_allowed_hosts.split(",") if h.strip()]
elif DEBUG:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]
else:
    raise ValueError(
        "Critical Error: 'ALLOWED_HOSTS' must be explicitly configured in production (DEBUG=False)."
    )

if not DEBUG and ("*" in ALLOWED_HOSTS or not ALLOWED_HOSTS):
    raise ValueError(
        "Critical Error: Wildcard '*' or empty 'ALLOWED_HOSTS' is forbidden in production (DEBUG=False)."
    )

if not DEBUG:
    # Production-only TLS, reverse-proxy, and cookie hardening
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.getenv("SECURE_SSL_REDIRECT", "true").strip().lower() in ("true", "1", "yes")
    SECURE_HSTS_SECONDS = int((os.getenv("SECURE_HSTS_SECONDS") or "31536000").strip())
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv("SECURE_HSTS_INCLUDE_SUBDOMAINS", "true").strip().lower() in ("true", "1", "yes")
    SECURE_HSTS_PRELOAD = os.getenv("SECURE_HSTS_PRELOAD", "false").strip().lower() in ("true", "1", "yes")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    CSRF_COOKIE_HTTPONLY = True

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'corsheaders',
    'api',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'api.middleware.SecurityHeadersMiddleware',
    'api.middleware.ExceptionSanitizationMiddleware',
    'api.middleware.UsageLoggerMiddleware',
]

AUTHENTICATION_BACKENDS = [
    'api.backends.EmailOrUsernameModelBackend',
    'django.contrib.auth.backends.ModelBackend',
]

ROOT_URLCONF = 'vishleshan_backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'vishleshan_backend.wsgi.application'
ASGI_APPLICATION = 'vishleshan_backend.asgi.application'

# Database configuration
DATABASE_URL = os.getenv("DATABASE_URL", "")
if DATABASE_URL:
    SYNC_DATABASE_URL = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
    conn_max_age = int(os.getenv("CONN_MAX_AGE", "0"))
    db_config = dj_database_url.parse(
        SYNC_DATABASE_URL,
        conn_max_age=conn_max_age,
        conn_health_checks=True,
    )
    db_config['ENGINE'] = 'django.db.backends.postgresql'
    db_config['DISABLE_SERVER_SIDE_CURSORS'] = True
    
    if 'sslmode' not in SYNC_DATABASE_URL:
        db_config.setdefault('OPTIONS', {})
        if 'sslmode' not in db_config['OPTIONS']:
            db_sslmode = os.getenv("DB_SSLMODE", "require" if not DEBUG else "")
            if db_sslmode:
                db_config['OPTIONS']['sslmode'] = db_sslmode
else:
    db_config = {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }

DATABASES = {
    'default': db_config
}

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# CORS Config
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True

allowed_origins_str = os.getenv("ALLOWED_ORIGINS", "")
if allowed_origins_str:
    CORS_ALLOWED_ORIGINS = [origin.strip() for origin in allowed_origins_str.split(",") if origin.strip()]
else:
    CORS_ALLOWED_ORIGINS = ["http://localhost:5173", "http://localhost:3000", "https://between.indevs.in"]
CORS_ALLOW_HEADERS = [
    'accept',
    'accept-encoding',
    'authorization',
    'content-type',
    'dnt',
    'origin',
    'user-agent',
    'x-csrftoken',
    'x-requested-with',
    'x-api-key',
    'X-API-Key',
    'x-developer-token',
    'X-Developer-Token',
    'x-seeker-token',
    'X-Seeker-Token',
    'x-recruiter-token',
    'X-Recruiter-Token',
]

# Custom directory configs for uploading/photos
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
PHOTO_DIR = os.getenv("PHOTO_DIR", "photos")

# File upload limit configs (10MB)
DATA_UPLOAD_MAX_MEMORY_SIZE = 10485760
FILE_UPLOAD_MAX_MEMORY_SIZE = 10485760

# Email provider selection (defaults to "brevo" for safe staged rollout & instant rollback)
# Supported values: "brevo" (django-anymail HTTP API) | "zeptomail" (Zoho CPaaS HTTPS API)
INSTALLED_APPS += [
    'anymail',
]

ANYMAIL = {
    "BREVO_API_KEY": os.getenv("BREVO_API_KEY"),
}

EMAIL_PROVIDER = (os.getenv("EMAIL_PROVIDER") or "brevo").strip().lower()
ZOHO_CPAAS_API_URL = (os.getenv("ZOHO_CPAAS_API_URL") or "https://cpaas.zoho.in/v1.1/email").strip()
ZOHO_CPAAS_API_KEY = (os.getenv("ZOHO_CPAAS_API_KEY") or "").strip()
ZOHO_CPAAS_TIMEOUT = float((os.getenv("ZOHO_CPAAS_TIMEOUT") or "15").strip())

if EMAIL_PROVIDER == "zeptomail":
    EMAIL_BACKEND = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"
elif EMAIL_PROVIDER == "brevo":
    EMAIL_BACKEND = "anymail.backends.brevo.EmailBackend"
elif EMAIL_PROVIDER in ("console", "locmem", "mock") and DEBUG:
    # Local development / test-only safe backends (never send real outbound emails).
    EMAIL_BACKEND = (
        "django.core.mail.backends.console.EmailBackend"
        if EMAIL_PROVIDER == "console"
        else "django.core.mail.backends.locmem.EmailBackend"
    )
else:
    raise ValueError(
        f"Critical Error: Unsupported EMAIL_PROVIDER '{EMAIL_PROVIDER}'. "
        "Expected 'brevo' or 'zeptomail' (or 'console'/'locmem'/'mock' when DEBUG=True)."
    )

DEFAULT_FROM_EMAIL = (os.getenv("MAIL_FROM") or "Between AI <support@between.indevs.in>").strip()
SERVER_EMAIL = (os.getenv("SERVER_EMAIL") or "support@between.indevs.in").strip()

# Recruitment & Proctoring Storage Settings (Cloudflare R2 recommended; optional until Phase 5)
PROCTORING_STORAGE_BACKEND = (os.getenv("PROCTORING_STORAGE_BACKEND") or "r2").strip().lower()
PROCTORING_VIDEO_BPS = int((os.getenv("PROCTORING_VIDEO_BPS") or "160000").strip())
PROCTORING_AUDIO_BPS = int((os.getenv("PROCTORING_AUDIO_BPS") or "32000").strip())
PROCTORING_CHUNK_SECONDS = int((os.getenv("PROCTORING_CHUNK_SECONDS") or "30").strip())
PROCTORING_SAFETY_MULTIPLIER = float((os.getenv("PROCTORING_SAFETY_MULTIPLIER") or "1.35").strip())
PROCTORING_DEFAULT_RETENTION_DAYS = int((os.getenv("PROCTORING_DEFAULT_RETENTION_DAYS") or "30").strip())
PROCTORING_GLOBAL_QUOTA_GB = float((os.getenv("PROCTORING_GLOBAL_QUOTA_GB") or "8").strip())
PROCTORING_SIGNED_URL_TTL_SECONDS = int((os.getenv("PROCTORING_SIGNED_URL_TTL_SECONDS") or "600").strip())
PROCTORING_MAX_CHUNK_BYTES = int((os.getenv("PROCTORING_MAX_CHUNK_BYTES") or str(10 * 1024 * 1024)).strip())
PROCTORING_GPS_INTERVAL_SECONDS = int((os.getenv("PROCTORING_GPS_INTERVAL_SECONDS") or "60").strip())
PROCTORING_LOCAL_ROOT = (os.getenv("PROCTORING_LOCAL_ROOT") or str(BASE_DIR / "private_proctoring")).strip()
PROCTORING_ALLOW_LOCAL_DEV_STORAGE = os.getenv("PROCTORING_ALLOW_LOCAL_DEV_STORAGE", "false").strip().lower() in ("true", "1", "yes")
PROCTORING_SIGNING_SECRET = (os.getenv("PROCTORING_SIGNING_SECRET") or "").strip()
RECRUITMENT_BULK_MAX_RECIPIENTS = int((os.getenv("RECRUITMENT_BULK_MAX_RECIPIENTS") or "50").strip())

R2_ACCOUNT_ID = (os.getenv("R2_ACCOUNT_ID") or "").strip()
R2_ENDPOINT_URL = (os.getenv("R2_ENDPOINT_URL") or "").strip()
R2_BUCKET_NAME = (os.getenv("R2_BUCKET_NAME") or "").strip()
R2_ACCESS_KEY_ID = (os.getenv("R2_ACCESS_KEY_ID") or "").strip()
R2_SECRET_ACCESS_KEY = (os.getenv("R2_SECRET_ACCESS_KEY") or "").strip()
R2_REGION = (os.getenv("R2_REGION") or "auto").strip()

# Prevent third-party HTTP clients (e.g., 2Factor GET URLs containing API keys/OTPs/phone numbers)
# from logging full request URLs at INFO level.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
}

