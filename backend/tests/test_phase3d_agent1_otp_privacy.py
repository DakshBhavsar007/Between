"""
Phase 3D Agent 1 — OTP, Two-Factor & Authentication Privacy Tests
─────────────────────────────────────────────────────────────────
Runs strictly on isolated SQLite :memory: with LocMemCache and mocked
httpx / send_email / Redis (zero Neon DB, zero real SMS/OTP/emails).

Covers:
1. CSPRNG `secrets.randbelow` used (never `random.randint`) for email & demo phone OTPs.
2. Zero OTP (full/partial), raw/masked phone, last-4, session_id, API key,
   provider response body, provider error text, URL, or raw exception in logs
   across both `twofactor_service.py` and `verification.py`.
3. Demo OTP fallback disabled by default (503, no cache/rate-limit mutation)
   and disabled even when DEBUG=True + ALLOW_DEMO_OTP=true under
   ENVIRONMENT=production/prod/staging, DJANGO_ENV=staging/production,
   APP_ENV=production/staging, RENDER=true/1, or RAILWAY_ENVIRONMENT set.
4. Invalid, expired, and replayed OTPs rejected (email & phone).
5. `60s` and `5/day` phone OTP rate limits preserved.
6. Provider failures return generic safe responses (no provider body, API key,
   URL, or exception text leaked) and reject path-injection/non-digit verify inputs.
7. Signup enumeration resistance: existing vs non-existing email returns
   identical 200 response including when `send_email` returns False or raises
   (and unsent OTP is deleted from cache; non-signup still returns 500).
"""

import json
import logging
import os
import unittest
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.db import connections
from django.test import RequestFactory, override_settings

from api.models import Company, DeveloperAccount, JobSeekerAccount
from api.services import twofactor_service
from api.views import verification as verification_views

FAKE_API_KEY = "fake-2factor-key-phase3d-0000"
SIGNUP_SAFE_MSG = "If this email is eligible, a verification code has been sent."


class _ListLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    @property
    def combined_text(self) -> str:
        formatter = logging.Formatter("%(name)s:%(levelname)s:%(message)s")
        parts = []
        for rec in self.records:
            parts.append(formatter.format(rec))
            if rec.exc_info:
                parts.append(formatter.formatException(rec.exc_info))
        return "\n".join(parts)


def _capture_logs(*logger_names):
    class _Ctx:
        def __init__(self, names):
            self.names = names
            self.handler = _ListLogHandler()
            self._saved = []

        def __enter__(self):
            for name in self.names:
                lgr = logging.getLogger(name)
                self._saved.append((lgr, lgr.level, lgr.propagate))
                lgr.setLevel(logging.DEBUG)
                lgr.propagate = False
                lgr.addHandler(self.handler)
            return self.handler

        def __exit__(self, exc_type, exc, tb):
            for lgr, old_level, old_prop in self._saved:
                lgr.removeHandler(self.handler)
                lgr.setLevel(old_level)
                lgr.propagate = old_prop
            return False

    return _Ctx(logger_names)


def _make_allow_redis_mock():
    store = {}
    mock_redis = MagicMock()
    mock_redis._store = store
    mock_redis.incr.return_value = 1
    mock_redis.expire.return_value = True
    mock_redis.ttl.return_value = 60
    mock_redis.exists.side_effect = lambda k: 1 if k in store else 0
    mock_redis.get.side_effect = lambda k: store.get(k)
    mock_redis.setex.side_effect = lambda k, _ttl, v: store.__setitem__(k, v) or True
    mock_redis.delete.side_effect = lambda k: 1 if store.pop(k, None) is not None else 0
    mock_redis.getdel.side_effect = lambda k: store.pop(k, None)
    return mock_redis


class Phase3DAgent1OtpPrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        vendor = connections["default"].vendor
        db_name = str(connections["default"].settings_dict.get("NAME"))
        is_in_memory = db_name == ":memory:" or (
            db_name.startswith("file:memorydb_") and "mode=memory" in db_name
        )
        if vendor != "sqlite" or not is_in_memory:
            raise AssertionError(
                f"Refusing to run Phase 3D Agent 1 tests outside SQLite :memory: "
                f"(got vendor={vendor!r}, NAME={db_name!r})"
            )
        cls.factory = RequestFactory()
        cls._settings_override = override_settings(
            DEBUG=False,
            CACHES={
                "default": {
                    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                    "LOCATION": "phase3d-agent1-cache",
                }
            },
        )
        cls._settings_override.enable()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_settings_override"):
            cls._settings_override.disable()
        super().tearDownClass()

    def setUp(self):
        cache.clear()
        self._clear_all()
        self._fake_redis = _make_allow_redis_mock()
        self._redis_patcher = patch("api.decorators.redis_client", self._fake_redis)
        self._redis_patcher.start()
        self.addCleanup(self._redis_patcher.stop)

        self._key_patcher = patch.object(twofactor_service, "TWOFACTOR_API_KEY", FAKE_API_KEY)
        self._key_patcher.start()
        self.addCleanup(self._key_patcher.stop)

        self._env_patcher = patch.dict(
            os.environ,
            {
                "ALLOW_DEMO_OTP": "false",
                "ENVIRONMENT": "development",
                "DJANGO_ENV": "development",
                "APP_ENV": "development",
                "RENDER": "false",
                "RAILWAY_ENVIRONMENT": "",
            },
            clear=False,
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

        self.company = Company.objects.create(
            name="Example Org",
            email="recruiter@example.com",
            password_hash="not-a-real-hash",
            email_verified=False,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Test Seeker",
            email="seeker@example.com",
            password_hash="not-a-real-hash",
            phone="+919000000001",
            email_verified=False,
            phone_verified=False,
            is_active=True,
        )
        self.developer = DeveloperAccount.objects.create(
            company_name="Example Dev",
            full_name="Test Dev",
            email="dev@example.com",
            password_hash="not-a-real-hash",
            phone="+919000000002",
            is_verified=False,
            phone_verified=False,
        )

    def tearDown(self):
        cache.clear()
        self._clear_all()

    def _clear_all(self):
        JobSeekerAccount.objects.all().delete()
        DeveloperAccount.objects.all().delete()
        Company.objects.all().delete()

    def _post_json(self, path, payload):
        return self.factory.post(
            path,
            data=json.dumps(payload),
            content_type="application/json",
        )

    @staticmethod
    def _json(resp):
        return json.loads(resp.content.decode("utf-8"))

    # ── 1. CSPRNG used instead of random.randint ─────────────────────────────

    def test_01_uses_secrets_randbelow_not_random_randint(self):
        self.assertFalse(hasattr(verification_views, "random"))

        # Email OTP uses secrets.randbelow(900000) + 100000
        with patch("api.views.verification.secrets.randbelow", return_value=23456) as mock_rb, \
             patch("api.views.verification.send_email", return_value=True):
            req = self._post_json(
                "/api/v1/auth/verification/send-email-otp",
                {"email": "fresh@example.com", "role": "seeker", "is_signup": True},
            )
            resp = verification_views.send_email_otp(req)
        self.assertEqual(resp.status_code, 200)
        mock_rb.assert_called_once_with(900000)
        self.assertEqual(self._fake_redis.get("otp:seeker:fresh@example.com"), "123456")

        # Reconciled stricter policy (hotfix/security-head): demo phone OTP remains disabled even with ALLOW_DEMO_OTP=true.
        cache.clear()
        with override_settings(DEBUG=True), \
             patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true"}), \
             patch("api.views.verification.secrets.randbelow", return_value=899999) as mock_rb, \
             patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
            req = self._post_json(
                "/api/v1/auth/verification/send-phone-otp",
                {"phone": "+919000000001", "role": "seeker", "email": self.seeker.email},
            )
            resp = verification_views.send_phone_otp(req)
        self.assertEqual(resp.status_code, 503)
        mock_rb.assert_not_called()
        self.assertIsNone(cache.get(f"phone_otp:seeker:{self.seeker.email}"))
        self.assertNotIn("999999", self._json(resp).get("error", ""))

        # Lower bound (0 -> 100000)
        cache.clear()
        self._fake_redis._store.clear()
        with patch("api.views.verification.secrets.randbelow", return_value=0) as mock_rb, \
             patch("api.views.verification.send_email", return_value=True):
            req = self._post_json(
                "/api/v1/auth/verification/send-email-otp",
                {"email": "low@example.com", "role": "seeker", "is_signup": True},
            )
            self.assertEqual(verification_views.send_email_otp(req).status_code, 200)
        mock_rb.assert_called_once_with(900000)
        self.assertEqual(self._fake_redis.get("otp:seeker:low@example.com"), "100000")

    # ── 2. Zero PII / OTP / secret leakage in logs ───────────────────────────

    def test_02_zero_sensitive_data_in_twofactor_and_verification_logs(self):
        raw_phone = "+919876543219"
        bare_phone = "9876543219"
        masked_phone = "******3219"
        last4 = "3219"
        session_id = "sess-privacy-sentinel-xyz789"
        otp_code = "647382"
        demo_otp = "583921"
        email_otp = "719284"
        provider_body = "PROVIDER_BODY_SECRET_TOKEN_991"
        provider_details = "PROVIDER_DETAILS_MSG_882"
        exc_secret = f"https://2factor.in/API/V1/{FAKE_API_KEY}/SMS/{bare_phone}/AUTOGEN boom-secret-773"

        with _capture_logs("api.services.twofactor_service", "api.views.verification") as logs:
            # send_otp success
            ok_send = MagicMock(status_code=200)
            ok_send.json.return_value = {"Status": "Success", "Details": session_id}
            with patch("httpx.get", return_value=ok_send):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": self.seeker.email},
                )
                self.assertEqual(verification_views.send_phone_otp(req).status_code, 200)

            # send_otp provider JSON error
            err_json_resp = MagicMock(status_code=200)
            err_json_resp.json.return_value = {"Status": "Error", "Details": provider_details}
            with patch("httpx.get", return_value=err_json_resp):
                twofactor_service.send_otp(raw_phone, method="voice")

            # send_otp non-200 response
            err_http_resp = MagicMock(status_code=502, text=provider_body)
            with patch("httpx.get", return_value=err_http_resp):
                twofactor_service.send_otp(raw_phone, method="sms")

            # send_otp exception containing URL/API key
            with patch("httpx.get", side_effect=RuntimeError(exc_secret)):
                twofactor_service.send_otp(raw_phone, method="sms")

            # verify_otp success
            ok_verify = MagicMock(status_code=200)
            ok_verify.json.return_value = {"Status": "Success", "Details": "OTP Matched"}
            with patch("httpx.get", return_value=ok_verify):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": self.seeker.email, "otp": otp_code},
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 200)

            # verify_otp JSON error
            fail_verify = MagicMock(status_code=200)
            fail_verify.json.return_value = {"Status": "Error", "Details": provider_details}
            with patch("httpx.get", return_value=fail_verify):
                twofactor_service.verify_otp(session_id, otp_code)

            # verify_otp non-200 response
            fail_http = MagicMock(status_code=400, text=provider_body)
            fail_http.json.return_value = {"Status": "Error", "Details": provider_details}
            with patch("httpx.get", return_value=fail_http):
                twofactor_service.verify_otp(session_id, otp_code)

            # verify_otp exception containing URL/API key
            with patch("httpx.get", side_effect=RuntimeError(exc_secret)):
                twofactor_service.verify_otp(session_id, otp_code)

            # send_email_otp + verify_email_otp
            with patch("api.views.verification.secrets.randbelow", return_value=int(email_otp) - 100000), \
                 patch("api.views.verification.send_email", return_value=True):
                self.assertEqual(
                    verification_views.send_email_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-email-otp",
                            {"email": self.seeker.email, "role": "seeker"},
                        )
                    ).status_code,
                    200,
                )
            self.assertEqual(
                verification_views.verify_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-email-otp",
                        {"email": self.seeker.email, "role": "seeker", "otp": email_otp},
                    )
                ).status_code,
                200,
            )

            # Reconciled stricter policy: demo phone OTP disabled unconditionally (503, zero logs)
            cache.clear()
            with override_settings(DEBUG=True), \
                 patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true"}), \
                 patch("api.views.verification.secrets.randbelow", return_value=int(demo_otp) - 100000), \
                 patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                self.assertEqual(
                    verification_views.send_phone_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-phone-otp",
                            {"phone": raw_phone, "role": "seeker", "email": self.seeker.email},
                        )
                    ).status_code,
                    503,
                )

            # Ensure arbitrary method string isn't echoed in logs either
            with patch("httpx.get", return_value=err_http_resp):
                twofactor_service.send_otp(raw_phone, method="ARBITRARY_SECRET_METHOD_441")

        log_text = logs.combined_text
        self.assertIn("RuntimeError", log_text)
        self.assertIn("502", log_text)
        self.assertIn("400", log_text)

        forbidden_values = (
            raw_phone,
            bare_phone,
            masked_phone,
            last4,
            session_id,
            FAKE_API_KEY,
            "2factor.in/API/V1",
            provider_body,
            provider_details,
            "boom-secret-773",
            "ARBITRARY_SECRET_METHOD_441",
            self.seeker.email,
            "Traceback",
        )
        for secret in forbidden_values:
            self.assertNotIn(secret, log_text)

        for code in (otp_code, demo_otp, email_otp):
            self.assertNotIn(code, log_text)
            self.assertNotIn(code[:3], log_text)
            self.assertNotIn(code[-3:], log_text)

    # ── 3. Demo OTP fail-closed across production-like env vars ──────────────

    def test_03_demo_otp_disabled_in_default_and_production_like_envs(self):
        cases = [
            ("default_off", False, {"ALLOW_DEMO_OTP": "false"}),
            ("debug_false", False, {"ALLOW_DEMO_OTP": "true"}),
            ("env_production", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "production"}),
            ("env_prod", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "prod"}),
            ("env_staging", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "staging"}),
            ("django_env_staging", True, {"ALLOW_DEMO_OTP": "true", "DJANGO_ENV": "staging"}),
            ("django_env_production", True, {"ALLOW_DEMO_OTP": "true", "DJANGO_ENV": "production"}),
            ("app_env_staging", True, {"ALLOW_DEMO_OTP": "true", "APP_ENV": "staging"}),
            ("app_env_prod", True, {"ALLOW_DEMO_OTP": "true", "APP_ENV": "prod"}),
            ("render_true", True, {"ALLOW_DEMO_OTP": "true", "RENDER": "true"}),
            ("render_1", True, {"ALLOW_DEMO_OTP": "true", "RENDER": "1"}),
            ("railway_set", True, {"ALLOW_DEMO_OTP": "true", "RAILWAY_ENVIRONMENT": "production"}),
            ("railway_dev_set", True, {"ALLOW_DEMO_OTP": "true", "RAILWAY_ENVIRONMENT": "development"}),
        ]

        phone = "+919000000001"
        for label, debug_val, env_updates in cases:
            with self.subTest(case=label):
                cache.clear()
                with override_settings(DEBUG=debug_val), \
                     patch.dict(os.environ, env_updates, clear=False), \
                     patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                    self.assertFalse(verification_views._is_demo_otp_enabled())
                    resp = verification_views.send_phone_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-phone-otp",
                            {"phone": phone, "role": "seeker", "email": self.seeker.email},
                        )
                    )
                self.assertEqual(resp.status_code, 503)
                self.assertNotIn("Simulated OTP", resp.content.decode("utf-8"))
                self.assertIsNone(cache.get(f"phone_otp:seeker:{self.seeker.email}"))
                self.assertIsNone(cache.get(f"phone_otp:seeker:{phone}"))
                self.assertIsNone(cache.get(f"phone_otp_limit_60s:seeker:{phone}"))
                self.assertIsNone(cache.get(f"phone_otp_limit_daily:seeker:{phone}"))

        # Reconciled stricter policy (hotfix/security-head): demo phone OTP remains disabled even with ALLOW_DEMO_OTP=true.
        cache.clear()
        with override_settings(DEBUG=True), \
             patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true"}, clear=False):
            self.assertFalse(verification_views._is_demo_otp_enabled())

    # ── 4. Invalid, expired, and replayed OTP rejected ───────────────────────

    def test_04_invalid_expired_and_replayed_otp_rejected(self):
        # Email OTP: wrong rejected, valid succeeds once, replay rejected, expired rejected
        with patch("api.views.verification.secrets.randbelow", return_value=123456), \
             patch("api.views.verification.send_email", return_value=True):
            self.assertEqual(
                verification_views.send_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-email-otp",
                        {"email": self.seeker.email, "role": "seeker"},
                    )
                ).status_code,
                200,
            )

        wrong_resp = verification_views.verify_email_otp(
            self._post_json(
                "/api/v1/auth/verification/verify-email-otp",
                {"email": self.seeker.email, "role": "seeker", "otp": "000000"},
            )
        )
        self.assertEqual(wrong_resp.status_code, 400)
        self.assertEqual(self._fake_redis.get(f"otp:seeker:{self.seeker.email}"), "223456")

        ok_resp = verification_views.verify_email_otp(
            self._post_json(
                "/api/v1/auth/verification/verify-email-otp",
                {"email": self.seeker.email, "role": "seeker", "otp": "223456"},
            )
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertIsNone(self._fake_redis.get(f"otp:seeker:{self.seeker.email}"))

        replay_resp = verification_views.verify_email_otp(
            self._post_json(
                "/api/v1/auth/verification/verify-email-otp",
                {"email": self.seeker.email, "role": "seeker", "otp": "223456"},
            )
        )
        self.assertEqual(replay_resp.status_code, 400)
        self.assertIn("expired", self._json(replay_resp)["error"].lower())

        # Phone OTP: wrong rejected (session kept), success deletes session, replay rejected
        phone = "+919000000001"
        cache.set(f"twofactor_session:seeker:{phone}", "sess-replay-check", timeout=300)
        with patch("api.services.twofactor_service.verify_otp", return_value={"success": False, "error": "Invalid verification code"}):
            r_bad = verification_views.verify_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email, "otp": "000000"},
                )
            )
            self.assertEqual(r_bad.status_code, 400)
            self.assertEqual(cache.get(f"twofactor_session:seeker:{phone}"), "sess-replay-check")

        with patch("api.services.twofactor_service.verify_otp", return_value={"success": True, "error": None}):
            r_good = verification_views.verify_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email, "otp": "223456"},
                )
            )
            self.assertEqual(r_good.status_code, 200)
            self.assertIsNone(cache.get(f"twofactor_session:seeker:{phone}"))

            # Replay must fail without calling provider again
            r_replay = verification_views.verify_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email, "otp": "223456"},
                )
            )
            self.assertEqual(r_replay.status_code, 400)

        # Provider substring "Not Matched" must NOT pass verify_otp
        not_matched = MagicMock(status_code=200)
        not_matched.json.return_value = {"Status": "Error", "Details": "OTP Not Matched"}
        with patch("httpx.get", return_value=not_matched):
            res = twofactor_service.verify_otp("sess-123", "111111")
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "Invalid verification code")

    # ── 5. 60s and 5/day phone OTP rate limits preserved ─────────────────────

    def test_05_phone_otp_60s_and_daily_rate_limits_preserved(self):
        phone = "+919000000001"
        with patch("api.services.twofactor_service.send_otp", return_value={"success": True, "session_id": "sess-rl", "error": None}):
            first = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(first.status_code, 200)

            second = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(second.status_code, 429)

            for _ in range(4):
                cache.delete(f"phone_otp_limit_60s:seeker:{phone}")
                r = verification_views.send_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": phone, "role": "seeker", "email": self.seeker.email},
                    )
                )
                self.assertEqual(r.status_code, 200)

            cache.delete(f"phone_otp_limit_60s:seeker:{phone}")
            sixth = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(sixth.status_code, 429)
            self.assertIn("daily limit", self._json(sixth)["error"].lower())

    # ── 6. Provider failures sanitized & path injection blocked ──────────────

    def test_06_provider_failures_sanitized_and_bad_inputs_rejected(self):
        raw_body = "RAW_GATEWAY_HTML_SECRET_555"
        raw_details = "ACCOUNT_BALANCE_ZERO_PRIVATE_666"
        exc_msg = f"GET https://2factor.in/API/V1/{FAKE_API_KEY}/SMS/919000000001/AUTOGEN failed"

        # send_otp non-200
        with patch("httpx.get", return_value=MagicMock(status_code=500, text=raw_body)):
            res = twofactor_service.send_otp("+919000000001")
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "SMS service unavailable")
        self.assertNotIn(raw_body, res["error"])

        # send_otp 200 Error
        r_err = MagicMock(status_code=200)
        r_err.json.return_value = {"Status": "Error", "Details": raw_details}
        with patch("httpx.get", return_value=r_err):
            res = twofactor_service.send_otp("+919000000001")
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "SMS service unavailable")
        self.assertNotIn(raw_details, res["error"])

        # send_otp exception
        with patch("httpx.get", side_effect=RuntimeError(exc_msg)):
            res = twofactor_service.send_otp("+919000000001")
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "SMS service unavailable")
        self.assertNotIn(FAKE_API_KEY, res["error"])

        # verify_otp 500 -> generic SMS service unavailable; 400 -> generic Invalid verification code
        with patch("httpx.get", return_value=MagicMock(status_code=503, text=raw_body)):
            res = twofactor_service.verify_otp("sess-ok", "123456")
        self.assertEqual(res, {"success": False, "error": "SMS service unavailable"})

        r_400 = MagicMock(status_code=400, text=raw_body)
        r_400.json.return_value = {"Status": "Error", "Details": raw_details}
        with patch("httpx.get", return_value=r_400):
            res = twofactor_service.verify_otp("sess-ok", "123456")
        self.assertEqual(res, {"success": False, "error": "Invalid verification code"})

        # verify_otp exception
        with patch("httpx.get", side_effect=RuntimeError(exc_msg)):
            res = twofactor_service.verify_otp("sess-ok", "123456")
        self.assertEqual(res, {"success": False, "error": "SMS service unavailable"})

        # Path-injection session_id and non-digit OTP never call httpx.get
        with patch("httpx.get") as mock_get:
            self.assertFalse(twofactor_service.verify_otp("../ADMIN/KEYS", "123456")["success"])
            self.assertFalse(twofactor_service.verify_otp("sess/extra", "123456")["success"])
            self.assertFalse(twofactor_service.verify_otp("sess-ok", "123456/extra")["success"])
            self.assertFalse(twofactor_service.verify_otp("sess-ok", "abc123")["success"])
            self.assertFalse(twofactor_service.send_otp("not-a-phone")["success"])
            mock_get.assert_not_called()

        # Missing API key returns generic error
        with patch.object(twofactor_service, "TWOFACTOR_API_KEY", None):
            self.assertEqual(twofactor_service.send_otp("+919000000001")["error"], "SMS service unavailable")
            self.assertEqual(twofactor_service.verify_otp("sess-ok", "123456")["error"], "SMS service unavailable")

    # ── 7. Signup enumeration resistance incl. send_email failure/exception ──

    def test_07_signup_enumeration_resistant_on_email_failure_and_exception(self):
        with _capture_logs("api.views.verification") as logs:
            for role, existing_email, new_email in (
                ("seeker", self.seeker.email, "new-seeker@example.com"),
                ("recruiter", self.company.email, "new-recruiter@example.com"),
                ("developer", self.developer.email, "new-dev@example.com"),
            ):
                with self.subTest(role=role):
                    cache.clear()
                    # Existing account -> 200 without sending email
                    with patch("api.views.verification.send_email") as mock_send:
                        r_exist = verification_views.send_email_otp(
                            self._post_json(
                                "/api/v1/auth/verification/send-email-otp",
                                {"email": existing_email, "role": role, "is_signup": True},
                            )
                        )
                        mock_send.assert_not_called()

                    # Non-existing account with send_email returning False -> identical 200 & OTP deleted
                    with patch("api.views.verification.send_email", return_value=False):
                        r_false = verification_views.send_email_otp(
                            self._post_json(
                                "/api/v1/auth/verification/send-email-otp",
                                {"email": new_email, "role": role, "is_signup": True},
                            )
                        )
                    self.assertEqual(r_exist.status_code, 200)
                    self.assertEqual(r_false.status_code, 200)
                    self.assertEqual(self._json(r_exist), self._json(r_false))
                    self.assertEqual(self._json(r_false)["data"]["message"], SIGNUP_SAFE_MSG)
                    self.assertIsNone(self._fake_redis.get(f"otp:{role}:{new_email}"))

                    # Non-existing account with send_email raising -> identical 200 & OTP deleted
                    with patch("api.views.verification.send_email", side_effect=RuntimeError("SMTP_SECRET_999")):
                        r_exc = verification_views.send_email_otp(
                            self._post_json(
                                "/api/v1/auth/verification/send-email-otp",
                                {"email": new_email, "role": role, "is_signup": True},
                            )
                        )
                    self.assertEqual(r_exc.status_code, 200)
                    self.assertEqual(self._json(r_exist), self._json(r_exc))
                    self.assertIsNone(self._fake_redis.get(f"otp:{role}:{new_email}"))

            # Non-signup failure still returns 500 and deletes unsent OTP
            with patch("api.views.verification.send_email", return_value=False):
                r_nonsignup = verification_views.send_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-email-otp",
                        {"email": self.seeker.email, "role": "seeker", "is_signup": False},
                    )
                )
            self.assertEqual(r_nonsignup.status_code, 500)
            self.assertIsNone(self._fake_redis.get(f"otp:seeker:{self.seeker.email}"))

        log_text = logs.combined_text
        self.assertIn("Email OTP delivery failed", log_text)
        self.assertIn("RuntimeError", log_text)
        self.assertNotIn("SMTP_SECRET_999", log_text)
        self.assertNotIn("new-seeker@example.com", log_text)
        self.assertNotIn("new-recruiter@example.com", log_text)
        self.assertNotIn("new-dev@example.com", log_text)
        self.assertNotIn(self.seeker.email, log_text)
        self.assertNotIn("Traceback", log_text)
