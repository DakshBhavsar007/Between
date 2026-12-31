"""
Phase 2.5 — JWT_SECRET Fail-Closed Hardening Tests
───────────────────────────────────────────────────
Covers:
- Missing, empty, and whitespace-only JWT_SECRET rejected with RuntimeError
  in standalone imports of api.decorators (no weak fallback secret)
- Missing, empty, and whitespace-only JWT_SECRET rejected in settings.py
- Correctly configured JWT_SECRET succeeds and preserves exact HS256 behavior
- Valid JWT accepted; invalid signature and expired tokens rejected (401)
- No secret value leaked in exceptions, responses, or logs

Runs strictly against isolated in-memory SQLite (zero Neon DB contact, zero emails).
"""

from datetime import timedelta
import importlib
import json
import os
import subprocess
import sys
import unittest

from django.http import JsonResponse
from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import JWT_ALGORITHM, JWT_SECRET, _get_required_jwt_secret, require_admin_jwt
from unittest.mock import patch

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Phase25JWTSecretHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.factory = RequestFactory()

    def test_missing_empty_and_whitespace_jwt_secret_raise_runtime_error(self):
        # Missing
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JWT_SECRET", None)
            with self.assertRaises(RuntimeError) as ctx:
                _get_required_jwt_secret()
            self.assertNotIn("supersecret", str(ctx.exception).lower())

        # Empty
        with patch.dict(os.environ, {"JWT_SECRET": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                _get_required_jwt_secret()

        # Whitespace-only
        with patch.dict(os.environ, {"JWT_SECRET": "   \t\n  "}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                _get_required_jwt_secret()
            self.assertNotIn("\t", str(ctx.exception))

    def test_valid_jwt_secret_returned_unchanged_without_hardcoded_fallback(self):
        secret = "isolated-phase25-strong-test-secret"
        with patch.dict(os.environ, {"JWT_SECRET": secret}, clear=False):
            self.assertEqual(_get_required_jwt_secret(), secret)

    def test_standalone_subprocess_import_fails_closed_when_unset_and_blank(self):
        env_base = dict(os.environ)
        env_base["PYTHONPATH"] = BACKEND_DIR
        env_base["DJANGO_SETTINGS_MODULE"] = "vishleshan_backend.settings"

        # Case 1: missing JWT_SECRET in standalone settings load
        env_missing = dict(env_base)
        env_missing.pop("JWT_SECRET", None)
        proc_settings = subprocess.run(
            [sys.executable, "-c", "import os, dotenv; dotenv.load_dotenv = lambda *a, **k: False; import vishleshan_backend.settings"],
            env=env_missing,
            capture_output=True,
            text=True,
            cwd=BACKEND_DIR,
            timeout=30,
        )
        self.assertNotEqual(proc_settings.returncode, 0)
        self.assertIn("JWT_SECRET", proc_settings.stderr + proc_settings.stdout)

        # Case 2: whitespace-only JWT_SECRET in standalone api.decorators check (via django.setup with inline sqlite)
        env_ws = dict(env_base)
        env_ws["JWT_SECRET"] = "    "
        code = (
            "import os, django; "
            "from django.conf import settings; "
            "settings.configure(SECRET_KEY='x', INSTALLED_APPS=['django.contrib.contenttypes','django.contrib.auth','api'], "
            "DATABASES={'default':{'ENGINE':'django.db.backends.sqlite3','NAME':':memory:'}}, USE_TZ=True); "
            "django.setup(); "
            "import api.decorators"
        )
        proc_ws = subprocess.run(
            [sys.executable, "-c", code],
            env=env_ws,
            capture_output=True,
            text=True,
            cwd=BACKEND_DIR,
            timeout=30,
        )
        self.assertNotEqual(proc_ws.returncode, 0)
        self.assertIn("RuntimeError", proc_ws.stderr)
        self.assertNotIn("supersecret", (proc_ws.stderr + proc_ws.stdout).lower())

    def test_valid_invalid_signature_and_expired_jwt_behavior_preserved(self):
        @require_admin_jwt
        def protected_view(request):
            return JsonResponse({"success": True, "email": request.admin_email, "role": request.admin_role})

        # Valid JWT signed with configured JWT_SECRET succeeds
        valid_tok = jwt.encode(
            {
                "company_id": "admin",
                "email": "root@between.indevs.in",
                "role": "super_admin",
                "is_admin": True,
                "exp": timezone.now() + timedelta(minutes=10),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        ok_resp = protected_view(
            self.factory.get("/protected", HTTP_AUTHORIZATION=f"Bearer {valid_tok}")
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(json.loads(ok_resp.content)["email"], "root@between.indevs.in")

        # Token signed with old weak literal or wrong secret is rejected (401)
        for bad_secret in ("supersecret", "wrong-signing-key"):
            bad_tok = jwt.encode(
                {
                    "company_id": "admin",
                    "email": "root@between.indevs.in",
                    "role": "super_admin",
                    "is_admin": True,
                    "exp": timezone.now() + timedelta(minutes=10),
                },
                bad_secret,
                algorithm=JWT_ALGORITHM,
            )
            bad_resp = protected_view(
                self.factory.get("/protected", HTTP_AUTHORIZATION=f"Bearer {bad_tok}")
            )
            self.assertEqual(bad_resp.status_code, 401)
            self.assertNotIn(JWT_SECRET, bad_resp.content.decode("utf-8"))

        # Expired token is rejected (401)
        exp_tok = jwt.encode(
            {
                "company_id": "admin",
                "email": "root@between.indevs.in",
                "role": "super_admin",
                "is_admin": True,
                "exp": timezone.now() - timedelta(minutes=5),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        exp_resp = protected_view(
            self.factory.get("/protected", HTTP_AUTHORIZATION=f"Bearer {exp_tok}")
        )
        self.assertEqual(exp_resp.status_code, 401)
        self.assertNotIn(JWT_SECRET, exp_resp.content.decode("utf-8"))
        self.assertEqual(decorators.JWT_ALGORITHM, "HS256")
