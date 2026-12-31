"""
Phase 2.4 — Bootstrap Initialization & Credential Safety Tests
──────────────────────────────────────────────────────────────
Covers:
- ensure_default_superuser and init_admin skip cleanly when ADMIN_EMAIL,
  ADMIN_PASSWORD, or both are missing/blank (never activate defaults)
- Existing administrator accounts and passwords are never silently reset
  or deleted on repeated initialization
- Explicitly configured bootstrap env vars create the expected superuser
  without leaking passwords to stdout
- ban_unban_user protects the authenticated JWT identity and configured
  ADMIN_EMAIL without relying on any hardcoded default email

Runs strictly against isolated in-memory SQLite (zero Neon DB contact, zero emails).
"""

from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.apps import ensure_default_superuser
from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import AdminBanLog, Company, DeveloperAccount, JobSeekerAccount
from api.views import admin_views

User = get_user_model()


def _make_admin_jwt(email: str, role: str = "super_admin") -> str:
    return jwt.encode(
        {
            "company_id": "admin",
            "email": email,
            "role": role,
            "is_admin": True,
            "exp": timezone.now() + timedelta(minutes=30),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


class Phase24BootstrapInitSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        AdminBanLog.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        DeveloperAccount.objects.all().delete()
        Company.objects.all().delete()
        User.objects.all().delete()

    def _run_ensure(self):
        buf = StringIO()
        with redirect_stdout(buf):
            ensure_default_superuser()
        return buf.getvalue()

    def _run_init_cmd(self):
        buf = StringIO()
        call_command("init_admin", stdout=buf)
        return buf.getvalue()

    def test_missing_env_vars_skip_both_initializers_without_creating_defaults(self):
        cases = [
            {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": "TestOnlyPassword!1"},
            {"ADMIN_EMAIL": "root@between.indevs.in", "ADMIN_PASSWORD": ""},
            {"ADMIN_EMAIL": "   ", "ADMIN_PASSWORD": "   "},
            {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""},
        ]
        for env in cases:
            with patch.dict(os.environ, env, clear=False):
                out1 = self._run_ensure()
                out2 = self._run_init_cmd()
                self.assertIn("skipped", out1.lower())
                self.assertIn("skipped", out2.lower())
                self.assertEqual(User.objects.count(), 0)
                self.assertNotIn("TestOnlyPassword!1", out1)
                self.assertNotIn("TestOnlyPassword!1", out2)

    def test_configured_ensure_creates_once_and_never_resets_existing_password(self):
        initial_pw = "InitStrong!Pass1"
        rotated_pw = "RotatedByOperator!2"
        new_env_pw = "ShouldNotOverwrite!3"
        env = {
            "ADMIN_USERNAME": "bootadmin",
            "ADMIN_EMAIL": "boot@between.indevs.in",
            "ADMIN_PASSWORD": initial_pw,
        }
        with patch.dict(os.environ, env, clear=False):
            out = self._run_ensure()
            self.assertNotIn(initial_pw, out)
            user = User.objects.get(username="bootadmin")
            self.assertTrue(user.is_superuser)
            self.assertTrue(user.is_staff)
            self.assertEqual(user.email, "boot@between.indevs.in")
            self.assertTrue(user.check_password(initial_pw))

            # Operator rotates password; repeated init with different env password MUST NOT reset it!
            user.set_password(rotated_pw)
            user.save(update_fields=["password"])
            old_hash = user.password

        with patch.dict(os.environ, {**env, "ADMIN_PASSWORD": new_env_pw}, clear=False):
            out_repeat = self._run_ensure()
            self.assertNotIn(new_env_pw, out_repeat)
            self.assertIn("unchanged", out_repeat.lower())
            user.refresh_from_db()
            self.assertEqual(user.password, old_hash)
            self.assertTrue(user.check_password(rotated_pw))
            self.assertFalse(user.check_password(new_env_pw))

    def test_configured_init_admin_creates_once_and_never_resets_existing_password(self):
        initial_pw = "CmdStrong!Pass1"
        rotated_pw = "CmdRotated!Pass2"
        env = {
            "ADMIN_USERNAME": "cmdadmin",
            "ADMIN_EMAIL": "cmd@between.indevs.in",
            "ADMIN_PASSWORD": initial_pw,
        }
        with patch.dict(os.environ, env, clear=False):
            out1 = self._run_init_cmd()
            self.assertNotIn(initial_pw, out1)
            user = User.objects.get(username="cmdadmin")
            self.assertTrue(user.is_superuser)
            self.assertTrue(user.check_password(initial_pw))

            user.set_password(rotated_pw)
            user.save(update_fields=["password"])
            old_hash = user.password

        with patch.dict(os.environ, {**env, "ADMIN_PASSWORD": "OtherEnvPassword!9"}, clear=False):
            out2 = self._run_init_cmd()
            self.assertNotIn("OtherEnvPassword!9", out2)
            self.assertIn("unchanged", out2.lower())
            user.refresh_from_db()
            self.assertEqual(user.password, old_hash)
            self.assertTrue(user.check_password(rotated_pw))

    def test_existing_admin_untouched_when_env_missing(self):
        existing = User.objects.create_superuser(
            username="existing",
            email="existing@between.indevs.in",
            password="ExistingPassword!1",
        )
        old_hash = existing.password
        with patch.dict(os.environ, {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""}, clear=False):
            self._run_ensure()
            self._run_init_cmd()
        existing.refresh_from_db()
        self.assertEqual(existing.password, old_hash)
        self.assertTrue(existing.is_superuser)
        self.assertEqual(User.objects.count(), 1)

    def test_ban_unban_self_ban_uses_verified_jwt_not_hardcoded_default(self):
        tok = _make_admin_jwt("root@between.indevs.in")
        self_seeker = JobSeekerAccount.objects.create(
            full_name="Root", email="root@between.indevs.in", password_hash="x"
        )
        legacy_default_seeker = JobSeekerAccount.objects.create(
            full_name="Other", email="admin@between.com", password_hash="x"
        )
        self_company = Company.objects.create(
            name="Root Co", email="root@between.indevs.in", password_hash="x"
        )
        self_dev = DeveloperAccount.objects.create(
            company_name="Root Dev", email="root@between.indevs.in", password_hash="x"
        )

        with patch("api.decorators.redis_client") as mock_redis:
            mock_redis.delete.return_value = 1
            mock_redis.exists.return_value = 0

            # With ADMIN_EMAIL unset: JWT actor cannot ban themselves across seeker/recruiter/developer
            with patch.dict(os.environ, {"ADMIN_EMAIL": ""}, clear=False):
                for utype, uid in (
                    ("seeker", self_seeker.id),
                    ("recruiter", self_company.id),
                    ("developer", self_dev.id),
                ):
                    req = self.factory.post(
                        "/api/v1/admin/users/ban",
                        data=json.dumps({"type": utype, "id": str(uid), "action": "ban"}),
                        content_type="application/json",
                        HTTP_AUTHORIZATION=f"Bearer {tok}",
                    )
                    resp = admin_views.ban_unban_user(req)
                    self.assertEqual(resp.status_code, 400, f"Self-ban should fail for {utype}")

                # Hardcoded legacy email is NOT implicitly protected when ADMIN_EMAIL is unset
                req_legacy = self.factory.post(
                    "/api/v1/admin/users/ban",
                    data=json.dumps({"type": "seeker", "id": str(legacy_default_seeker.id), "action": "ban"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok}",
                )
                resp_legacy = admin_views.ban_unban_user(req_legacy)
                self.assertEqual(resp_legacy.status_code, 200)
                legacy_default_seeker.refresh_from_db()
                self.assertTrue(legacy_default_seeker.is_banned)

            # When ADMIN_EMAIL is explicitly configured, it is protected even from another admin JWT
            other_tok = _make_admin_jwt("second.admin@between.indevs.in")
            with patch.dict(os.environ, {"ADMIN_EMAIL": "root@between.indevs.in"}, clear=False):
                req_cfg = self.factory.post(
                    "/api/v1/admin/users/ban",
                    data=json.dumps({"type": "seeker", "id": str(self_seeker.id), "action": "ban"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {other_tok}",
                )
                self.assertEqual(admin_views.ban_unban_user(req_cfg).status_code, 400)
