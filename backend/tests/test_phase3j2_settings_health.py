"""
Phase 3J.2 — Django 5.1 STORAGES / WhiteNoise / Security & Health-Check Tests
──────────────────────────────────────────────────────────────────────────────
Runs strictly offline on SQLite :memory: with zero live DB/Redis/network calls.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime

from django.conf import settings
from django.core.files.storage import FileSystemStorage, storages
from django.test import Client, SimpleTestCase, override_settings
from django.urls import resolve
from whitenoise.storage import CompressedStaticFilesStorage

from api.views import companies as companies_views
from vishleshan_backend import urls as root_urls

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Phase3J2SettingsAndHealthTests(SimpleTestCase):
    def test_storages_uses_django51_dict_and_removes_deprecated_setting(self):
        self.assertEqual(
            settings.STORAGES["default"]["BACKEND"],
            "django.core.files.storage.FileSystemStorage",
        )
        self.assertEqual(
            settings.STORAGES["staticfiles"]["BACKEND"],
            "whitenoise.storage.CompressedStaticFilesStorage",
        )
        self.assertIs(type(storages["default"]), FileSystemStorage)
        self.assertIs(type(storages["staticfiles"]), CompressedStaticFilesStorage)
        self.assertFalse(hasattr(settings, "STATICFILES_STORAGE"))
        self.assertEqual(settings.STATIC_URL, "/static/")
        self.assertEqual(settings.STATIC_ROOT, settings.BASE_DIR / "staticfiles")

    def test_whitenoise_middleware_present(self):
        self.assertIn("whitenoise.middleware.WhiteNoiseMiddleware", settings.MIDDLEWARE)
        self.assertIn("api.middleware.SecurityHeadersMiddleware", settings.MIDDLEWARE)

    def test_production_settings_debug_false_subprocess(self):
        env = dict(os.environ)
        env.update(
            {
                "DEBUG": "false",
                "DATABASE_URL": "sqlite:///:memory:",
                "JWT_SECRET": "a" * 32,
                "GEMINI_API_KEY": "test-g",
                "ALLOWED_HOSTS": "api.between.indevs.in",
                "PYTHONPATH": BACKEND_DIR,
            }
        )
        code = (
            "import json, dotenv; "
            "dotenv.load_dotenv = lambda *a, **k: False; "
            "import vishleshan_backend.settings as s; "
            "print(json.dumps({"
            "'has_legacy_staticfiles_storage': hasattr(s, 'STATICFILES_STORAGE'), "
            "'default_backend': s.STORAGES['default']['BACKEND'], "
            "'staticfiles_backend': s.STORAGES['staticfiles']['BACKEND'], "
            "'secure_proxy_ssl_header': list(s.SECURE_PROXY_SSL_HEADER), "
            "'secure_ssl_redirect': s.SECURE_SSL_REDIRECT, "
            "'session_cookie_secure': s.SESSION_COOKIE_SECURE, "
            "'csrf_cookie_secure': s.CSRF_COOKIE_SECURE, "
            "'has_security_middleware': 'django.middleware.security.SecurityMiddleware' in s.MIDDLEWARE, "
            "'secure_redirect_exempt': list(getattr(s, 'SECURE_REDIRECT_EXEMPT', []))"
            "}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            cwd=BACKEND_DIR,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(data["has_legacy_staticfiles_storage"])
        self.assertEqual(data["default_backend"], "django.core.files.storage.FileSystemStorage")
        self.assertEqual(data["staticfiles_backend"], "whitenoise.storage.CompressedStaticFilesStorage")
        self.assertEqual(data["secure_proxy_ssl_header"], ["HTTP_X_FORWARDED_PROTO", "https"])
        self.assertTrue(data["secure_ssl_redirect"])
        self.assertTrue(data["session_cookie_secure"])
        self.assertTrue(data["csrf_cookie_secure"])

        # SecurityMiddleware is not currently in MIDDLEWARE, so SECURE_REDIRECT_EXEMPT
        # would be a no-op if configured without it. If SecurityMiddleware is enabled later,
        # require SECURE_REDIRECT_EXEMPT to exempt health and healthz.
        if data["has_security_middleware"]:
            patterns = [re.compile(p) for p in data["secure_redirect_exempt"]]
            for candidate in ("health", "healthz"):
                self.assertTrue(
                    any(pat.search(candidate) for pat in patterns),
                    f"SECURE_REDIRECT_EXEMPT must match {candidate!r} when SecurityMiddleware is active",
                )
        else:
            self.assertEqual(data["secure_redirect_exempt"], [])

    def test_health_url_resolution(self):
        root_health = resolve("/health")
        self.assertIs(root_health.func, root_urls.health_check)
        self.assertEqual(root_health.url_name, "root-health")

        root_healthz = resolve("/healthz")
        self.assertIs(root_healthz.func, root_urls.health_check)
        self.assertEqual(root_healthz.url_name, "root-healthz")

        api_health = resolve("/api/v1/health")
        self.assertIs(api_health.func, companies_views.health_check)
        self.assertEqual(api_health.url_name, "api-v1-health")

    @override_settings(
        DEBUG=False,
        ROOT_URLCONF="vishleshan_backend.urls",
        ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
        SECURE_SSL_REDIRECT=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_health_endpoints_return_accurate_liveness_when_debug_false(self):
        client = Client()
        for path in ("/health", "/healthz", "/api/v1/health"):
            for extra in ({}, {"HTTP_X_FORWARDED_PROTO": "https"}):
                with self.subTest(path=path, extra=extra):
                    resp = client.get(path, **extra)
                    self.assertEqual(resp.status_code, 200)
                    payload = resp.json()
                    self.assertEqual(set(payload.keys()), {"status", "service", "timestamp"})
                    self.assertEqual(payload["status"], "healthy")
                    self.assertEqual(payload["service"], "Between AI Engine API")
                    datetime.fromisoformat(payload["timestamp"])
                    # Must not falsely report unprobed dependencies as ok
                    self.assertNotIn("database", payload)
                    self.assertNotIn("redis", payload)
                    self.assertNotIn("checks", payload)
                    # SecurityHeadersMiddleware headers applied
                    self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(resp["X-Frame-Options"], "DENY")
                    self.assertIn("max-age=31536000", resp["Strict-Transport-Security"])
                    self.assertIn("Content-Security-Policy", resp)
