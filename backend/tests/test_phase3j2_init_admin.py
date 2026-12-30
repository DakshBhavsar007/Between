"""
Phase 3J.2 — init_admin & Admin Env Configuration Consistency Tests
──────────────────────────────────────────────────────────────────
Covers:
- Missing/blank/quoted-blank ADMIN_EMAIL, ADMIN_PASSWORD, or both skip cleanly
  (zero users created, exit 0)
- Invalid credentials on admin_login return 401; missing env returns 503
- Existing user (matching username OR case-insensitive email) is untouched,
  password is never overwritten, repeated calls are idempotent
- DB failure during init_admin raises CommandError without leaking raw
  exception text, password, or email in exception, chain, stdout, or logs
- Paired-quote and whitespace normalization behaves identically across
  init_admin, ensure_default_superuser, admin_login, and ban_unban_user
- Unmatched quotes in passwords (e.g. PassWord'1, PassWord') are preserved
- log_admin_action fallback uses 'unknown' instead of 'admin@between.com'
- create_support_ticket Redis warning logs create_support_ticket (not admin_login)

Runs strictly against isolated in-memory SQLite (zero live DB/Redis/email).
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
from django.core.management.base import CommandError
from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.apps import (
    ensure_default_superuser,
    normalize_admin_email,
    normalize_admin_password,
    normalize_admin_username,
)
from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import AdminAuditLog, AdminBanLog, Company, JobSeekerAccount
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


class Phase3J2InitAdminConsistencyTests(unittest.TestCase):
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
        AdminAuditLog.objects.all().delete()
        AdminBanLog.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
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

    def test_normalization_helpers_strip_paired_quotes_and_preserve_unmatched(self):
        self.assertEqual(
            normalize_admin_email(' "Root@Between.indevs.in" '),
            "root@between.indevs.in",
        )
        self.assertEqual(
            normalize_admin_email(" 'Root@Between.indevs.in' "),
            "root@between.indevs.in",
        )
        self.assertEqual(normalize_admin_email(' "   " '), "")
        self.assertEqual(normalize_admin_email(None), "")

        self.assertEqual(normalize_admin_password(" 'Str0ng!Pass' "), "Str0ng!Pass")
        self.assertEqual(normalize_admin_password(' "Str0ng!Pass" '), "Str0ng!Pass")
        self.assertEqual(normalize_admin_password("PassWord'1"), "PassWord'1")
        self.assertEqual(normalize_admin_password("PassWord'"), "PassWord'")
        self.assertEqual(normalize_admin_password("'PassWord"), "'PassWord")
        self.assertEqual(normalize_admin_password('my"Pass\''), 'my"Pass\'')
        self.assertEqual(normalize_admin_password(" '   ' "), "")
        self.assertEqual(normalize_admin_password(None), "")

        self.assertEqual(normalize_admin_username(' "bootadmin" '), "bootadmin")
        self.assertEqual(normalize_admin_username(" '   ' "), "admin")
        self.assertEqual(normalize_admin_username(""), "admin")
        self.assertEqual(normalize_admin_username(None), "admin")

    def test_missing_or_blank_env_vars_skip_cleanly_zero_users(self):
        cases = [
            {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": "TestOnlyPassword!1"},
            {"ADMIN_EMAIL": "root@between.indevs.in", "ADMIN_PASSWORD": ""},
            {"ADMIN_EMAIL": "   ", "ADMIN_PASSWORD": "   "},
            {"ADMIN_EMAIL": '""', "ADMIN_PASSWORD": "''"},
            {"ADMIN_EMAIL": " '   ' ", "ADMIN_PASSWORD": ' "   " '},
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

    def test_admin_login_missing_env_503_and_invalid_creds_401(self):
        with patch("api.views.admin_views.redis_client") as mock_redis:
            mock_redis.incr.return_value = 1

            for env in (
                {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""},
                {"ADMIN_EMAIL": "root@between.indevs.in", "ADMIN_PASSWORD": " '   ' "},
                {"ADMIN_EMAIL": '""', "ADMIN_PASSWORD": "Str0ng!Pass"},
            ):
                with patch.dict(os.environ, env, clear=False):
                    req = self.factory.post(
                        "/api/v1/admin/auth/login",
                        data=json.dumps({"email": "root@between.indevs.in", "password": "x"}),
                        content_type="application/json",
                    )
                    self.assertEqual(admin_views.admin_login(req).status_code, 503)

            with patch.dict(
                os.environ,
                {"ADMIN_EMAIL": ' "Root@Between.indevs.in" ', "ADMIN_PASSWORD": " 'Str0ng!Pass' "},
                clear=False,
            ):
                req_bad = self.factory.post(
                    "/api/v1/admin/auth/login",
                    data=json.dumps({"email": "root@between.indevs.in", "password": "wrong"}),
                    content_type="application/json",
                )
                self.assertEqual(admin_views.admin_login(req_bad).status_code, 401)

    def test_existing_user_by_username_or_email_untouched_and_idempotent(self):
        # Match by username
        u1 = User.objects.create_superuser(
            username="existinguser",
            email="original@between.indevs.in",
            password="OriginalPassword!1",
        )
        hash1 = u1.password
        env_username_match = {
            "ADMIN_USERNAME": "existinguser",
            "ADMIN_EMAIL": "different@between.indevs.in",
            "ADMIN_PASSWORD": "NewEnvPassword!2",
        }
        with patch.dict(os.environ, env_username_match, clear=False):
            self._run_init_cmd()
            self._run_init_cmd()
            self._run_ensure()
        u1.refresh_from_db()
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(u1.password, hash1)
        self.assertTrue(u1.check_password("OriginalPassword!1"))
        self.assertFalse(u1.check_password("NewEnvPassword!2"))
        self.assertEqual(u1.email, "original@between.indevs.in")

        # Match by case-insensitive email with different username
        env_email_match = {
            "ADMIN_USERNAME": "othername",
            "ADMIN_EMAIL": ' "ORIGINAL@between.indevs.in" ',
            "ADMIN_PASSWORD": " 'AnotherPassword!3' ",
        }
        with patch.dict(os.environ, env_email_match, clear=False):
            self._run_init_cmd()
            self._run_ensure()
        u1.refresh_from_db()
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(u1.password, hash1)
        self.assertEqual(u1.username, "existinguser")

    def test_init_admin_db_failure_raises_command_error_without_secret_leak(self):
        secret_err = "secret-db-password-leak"
        secret_pw = "SuperSecretAdminPw!9"
        secret_email = "secret-root@between.indevs.in"
        env = {
            "ADMIN_USERNAME": "failadmin",
            "ADMIN_EMAIL": secret_email,
            "ADMIN_PASSWORD": secret_pw,
        }

        for patch_target in (
            "django.contrib.auth.models.User.objects.filter",
            "django.contrib.auth.models.User.objects.create_superuser",
        ):
            out = StringIO()
            with patch.dict(os.environ, env, clear=False), patch(
                patch_target, side_effect=RuntimeError(secret_err)
            ), self.assertLogs("api.management.commands.init_admin", level="ERROR") as log_ctx:
                with self.assertRaises(CommandError) as exc_ctx:
                    call_command("init_admin", stdout=out)

            exc = exc_ctx.exception
            self.assertEqual(str(exc), "Error initializing superuser.")
            self.assertIsNone(exc.__cause__)
            self.assertTrue(exc.__suppress_context__)
            combined = " ".join([str(exc), out.getvalue(), *log_ctx.output])
            self.assertNotIn(secret_err, combined)
            self.assertNotIn(secret_pw, combined)
            self.assertNotIn(secret_email, combined)
            self.assertIn("RuntimeError", " ".join(log_ctx.output))

    def test_paired_quote_and_whitespace_consistency_across_all_entrypoints(self):
        env = {
            "ADMIN_USERNAME": ' "rootadmin" ',
            "ADMIN_EMAIL": ' "Root@Between.indevs.in" ',
            "ADMIN_PASSWORD": " 'Str0ng!Pass' ",
        }
        with patch.dict(os.environ, env, clear=False):
            out_cmd = self._run_init_cmd()
            self.assertNotIn("Str0ng!Pass", out_cmd)
            u = User.objects.get(username="rootadmin")
            self.assertEqual(u.email, "root@between.indevs.in")
            self.assertTrue(u.check_password("Str0ng!Pass"))

            # Idempotent ensure_default_superuser recognizes the same normalized account
            out_ensure = self._run_ensure()
            self.assertIn("already exists", out_ensure.lower())
            self.assertEqual(User.objects.count(), 1)

            # admin_login accepts the normalized credentials
            with patch("api.views.admin_views.redis_client") as mock_redis:
                mock_redis.incr.return_value = 1
                req_login = self.factory.post(
                    "/api/v1/admin/auth/login",
                    data=json.dumps({"email": "root@between.indevs.in", "password": "Str0ng!Pass"}),
                    content_type="application/json",
                )
                resp_login = admin_views.admin_login(req_login)
                self.assertEqual(resp_login.status_code, 200)
                body = json.loads(resp_login.content)["data"]
                self.assertEqual(body["email"], "root@between.indevs.in")

            # ban_unban_user protects normalized configured ADMIN_EMAIL from another admin JWT
            target = JobSeekerAccount.objects.create(
                full_name="Root", email="root@between.indevs.in", password_hash="x"
            )
            other_tok = _make_admin_jwt("second.admin@between.indevs.in")
            with patch("api.decorators.redis_client") as mock_dec_redis:
                mock_dec_redis.delete.return_value = 1
                mock_dec_redis.exists.return_value = 0
                req_ban = self.factory.post(
                    "/api/v1/admin/users/ban",
                    data=json.dumps({"type": "seeker", "id": str(target.id), "action": "ban"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {other_tok}",
                )
                self.assertEqual(admin_views.ban_unban_user(req_ban).status_code, 400)

        # ensure_default_superuser also creates identically normalized account from scratch
        User.objects.all().delete()
        with patch.dict(os.environ, env, clear=False):
            self._run_ensure()
            u2 = User.objects.get(username="rootadmin")
            self.assertEqual(u2.email, "root@between.indevs.in")
            self.assertTrue(u2.check_password("Str0ng!Pass"))

    def test_password_with_unmatched_quote_not_corrupted(self):
        for pw in ("PassWord'1", "PassWord'"):
            User.objects.all().delete()
            env = {
                "ADMIN_USERNAME": "quoteadmin",
                "ADMIN_EMAIL": "quote@between.indevs.in",
                "ADMIN_PASSWORD": pw,
            }
            with patch.dict(os.environ, env, clear=False):
                self._run_init_cmd()
                u = User.objects.get(username="quoteadmin")
                self.assertTrue(u.check_password(pw))

                with patch("api.views.admin_views.redis_client") as mock_redis:
                    mock_redis.incr.return_value = 1
                    req = self.factory.post(
                        "/api/v1/admin/auth/login",
                        data=json.dumps({"email": "quote@between.indevs.in", "password": pw}),
                        content_type="application/json",
                    )
                    self.assertEqual(admin_views.admin_login(req).status_code, 200)

            User.objects.all().delete()
            with patch.dict(os.environ, env, clear=False):
                self._run_ensure()
                u2 = User.objects.get(username="quoteadmin")
                self.assertTrue(u2.check_password(pw))

    def test_audit_log_fallback_is_unknown_and_ticket_redis_log_fixed(self):
        req = self.factory.post("/api/v1/admin/test")
        admin_views.log_admin_action(req, "test_action", "test", "123")
        log_row = AdminAuditLog.objects.get(action="test_action")
        self.assertEqual(log_row.admin_email, "unknown")

        req_none = self.factory.post("/api/v1/admin/test")
        req_none.admin_email = None
        admin_views.log_admin_action(req_none, "test_action_none", "test", "456")
        log_row_none = AdminAuditLog.objects.get(action="test_action_none")
        self.assertEqual(log_row_none.admin_email, "unknown")

        with patch("api.views.admin_views.redis_client") as mock_redis, patch(
            "api.views.admin_views.send_support_ticket_confirmation"
        ), self.assertLogs("api.views.admin_views", level="ERROR") as log_ctx:
            mock_redis.incr.side_effect = ConnectionError("redis down")
            ticket_req = self.factory.post(
                "/api/v1/support/ticket",
                data=json.dumps(
                    {
                        "name": "Alice",
                        "email": "alice@example.com",
                        "subject": "Help",
                        "message": "Need help",
                    }
                ),
                content_type="application/json",
            )
            resp = admin_views.create_support_ticket(ticket_req)
            self.assertEqual(resp.status_code, 503)
            joined = " ".join(log_ctx.output)
            self.assertIn("Redis rate limit error in create_support_ticket", joined)
            self.assertNotIn("admin_login", joined)

        # admin_login also fails closed (503) on Redis outage and rejects non-string password (400)
        with patch("api.views.admin_views.redis_client") as mock_redis, self.assertLogs(
            "api.views.admin_views", level="ERROR"
        ):
            mock_redis.incr.side_effect = ConnectionError("secret-redis-host")
            login_req = self.factory.post(
                "/api/v1/admin/auth/login",
                data=json.dumps({"email": "a@example.com", "password": "pw"}),
                content_type="application/json",
            )
            r_login_503 = admin_views.admin_login(login_req)
            self.assertEqual(r_login_503.status_code, 503)
            self.assertNotIn("secret-redis-host", r_login_503.content.decode("utf-8"))

        bad_pw_req = self.factory.post(
            "/api/v1/admin/auth/login",
            data=json.dumps({"email": "a@example.com", "password": ["not", "a", "str"]}),
            content_type="application/json",
        )
        self.assertEqual(admin_views.admin_login(bad_pw_req).status_code, 400)

        # recruiter_auth.logout strips Bearer token whitespace to match decorators.py
        from api.views import recruiter_auth
        with patch("api.decorators.redis_client") as mock_rc:
            lo_req = self.factory.post("/api/v1/auth/logout", HTTP_AUTHORIZATION="Bearer  tok123  ")
            self.assertEqual(recruiter_auth.logout(lo_req).status_code, 200)
            mock_rc.setex.assert_called_once()
            self.assertEqual(mock_rc.setex.call_args[0][0], "blacklist:tok123")

        # admin_mail_studio rate limit fails closed on Redis outage
        from api.views import admin_mail_studio
        with patch("api.views.admin_mail_studio.redis_client") as mock_mail_rc:
            mock_mail_rc.incr.side_effect = ConnectionError("redis down")
            state, _retry = admin_mail_studio._check_admin_mail_rate_limit("a@example.com", "bulk_send", 5, 300)
            self.assertEqual(state, "unavailable")

        # pipeline bootstrap email normalization handles paired quotes consistently
        from api.services import candidate_pipeline_service
        with patch.dict(os.environ, {"ADMIN_EMAIL": ' "Root@Between.indevs.in" '}, clear=False):
            _, resolved_email = candidate_pipeline_service._resolve_assignable_recruiter(
                "root@between.indevs.in",
                None,
                actor_email="root@between.indevs.in",
                actor_role="super_admin",
            )
            self.assertEqual(resolved_email, "root@between.indevs.in")
