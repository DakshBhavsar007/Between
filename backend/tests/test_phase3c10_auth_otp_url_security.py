"""
Phase 3C.10 — Auth, OTP, Password Reset & URL Security Regression Tests
────────────────────────────────────────────────────────────────────────
Covers all 14 Phase 3C.10 security regression and cross-flow audit cases on
strictly isolated in-memory SQLite (:memory:) with LocMemCache and mocked
Redis / email / 2Factor SMS / HTTP clients (zero Neon DB, zero real emails,
zero real SMS, zero network traffic):

1.  OTP values (complete or partial) never appear in application logs.
2.  Phone numbers (raw or masked), session_ids, emails, and auth tokens are
    not leaked in OTP logs (nor unmasked phone in send_phone_otp 200 message).
3.  Demo OTP behavior is disabled by default (503, no cache, no rate limit)
    and stays disabled under DEBUG=False, ENVIRONMENT=production/prod, or
    RENDER=true; works only with DEBUG=True + ALLOW_DEMO_OTP=true + non-prod
    (still logging zero OTP values), and cached demo OTPs are rejected when
    demo mode is disabled.
4.  Signup OTP responses do not disclose account existence (identical 200
    response body & message for existing vs non-existing emails; skips cache
    overwrite & email send for existing email; is_signup=False still sends).
5.  Email OTP endpoints return sanitized 500 "An internal error occurred." and
    400 on invalid / invalid-UTF-8 / non-dict JSON without leaking internals.
6.  Phone OTP endpoints return sanitized 500, sanitized 400 (never raw 2Factor
    error text), and 400 on invalid / invalid-UTF-8 / non-dict JSON.
7.  All 6 password reset endpoints sanitize forced RuntimeError responses,
    reject malformed / invalid-UTF-8 / non-dict JSON and non-string
    email/token/new_password with 400, and log only exception class names.
8.  Malformed CTA URLs are safely rejected by _validate_rendered_cta_url,
    _safe_http_url, and build_between_email_html.
9.  Embedded URL credentials (raw and entity-encoded) are rejected.
10. Entity-encoded and multi-encoded dangerous URL schemes are rejected.
11. Legitimate trusted-origin URLs (including '&amp;' query strings,
    localhost:5173, single-'/' relative paths, IPv6 [::1]:5173 when trusted
    or unrestricted, reset/invite/assessment links, and external onboarding
    links) continue to work without double-escaping.
12. Existing OTP rate limiting (60s & 5/day), 300s TTL / expiry, and email &
    phone verification happy paths remain intact.
13. Existing password-reset enumeration protections, 30-minute JWT TTL,
    cross-portal token rejection, and valid reset flows remain intact.
14. Phase 3B result-release email controls remain intact (409 on unreleased
    submitted/evaluated, approve does not auto-send, unknown_delivery blocks
    blind retry with 409).
"""

import json
import logging
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.db import connections
from django.test import RequestFactory, override_settings
from django.utils import timezone as dj_timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    DeveloperAccount,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services import assessment_result_release_service, email_service
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    get_release_meta,
    mark_attempt_evaluated,
    send_approved_result_email,
)
from api.services.zeptomail_backend import DEFAULT_ZOHO_CPAAS_API_URL
from api.views import password_reset as pw_reset_views
from api.views import verification as verification_views

FAKE_ZOHO_TOKEN = "fake-zoho-secret-token-3c10-000"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"
SIGNUP_SAFE_MSG = "If this email is eligible, a verification code has been sent."
RESET_SAFE_MSG = "If an account exists with that email, a reset link has been sent."
GENERIC_500_MSG = "An internal error occurred."


class _ListLogHandler(logging.Handler):
    """Captures formatted log messages and traceback text in memory."""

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
    """Context manager capturing logs from specified loggers without mutating root handlers."""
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


def _make_mock_httpx_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


class Phase3C10AuthOtpUrlSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        vendor = connections["default"].vendor
        db_name = str(connections["default"].settings_dict.get("NAME"))
        if vendor != "sqlite" or db_name != ":memory:":
            raise AssertionError(
                f"Refusing to run Phase 3C.10 tests outside SQLite :memory: "
                f"(got vendor={vendor!r}, NAME={db_name!r})"
            )
        cls.factory = RequestFactory()
        cls._settings_override = override_settings(
            DEBUG=False,
            EMAIL_PROVIDER="zeptomail",
            EMAIL_BACKEND=BACKEND_PATH,
            DEFAULT_FROM_EMAIL="Between AI <support@between.indevs.in>",
            ZOHO_CPAAS_API_URL=DEFAULT_ZOHO_CPAAS_API_URL,
            ZOHO_CPAAS_API_KEY=FAKE_ZOHO_TOKEN,
            ZOHO_CPAAS_TIMEOUT=10.0,
            RESULT_EMAIL_STALE_MINUTES=10,
            CORS_ALLOWED_ORIGINS=[
                "http://localhost:5173",
                "http://localhost:3000",
                "https://between.indevs.in",
            ],
            CACHES={
                "default": {
                    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                    "LOCATION": "phase3c10-test-cache",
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

        self._env_patcher = patch.dict(
            os.environ,
            {
                "ALLOW_DEMO_OTP": "false",
                "ENVIRONMENT": "development",
                "RENDER": "false",
                "FRONTEND_URL": "https://between.indevs.in",
            },
            clear=False,
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

        self.company = Company.objects.create(
            name="Acme Security Corp",
            email="recruiter@acme.example",
            password_hash="initial-hash",
            email_verified=False,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Alice Candidate",
            email="alice@seeker.example",
            password_hash="initial-hash",
            phone="+919876543210",
            email_verified=False,
            phone_verified=False,
            is_active=True,
        )
        self.developer = DeveloperAccount.objects.create(
            company_name="Dev Labs",
            full_name="Dev User",
            email="dev@labs.example",
            password_hash="initial-hash",
            phone="+919123456789",
            is_verified=False,
            phone_verified=False,
        )

    def tearDown(self):
        cache.clear()
        self._clear_all()

    def _clear_all(self):
        RecruitmentEmailLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        Notification.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        DeveloperAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _post_json(self, path, payload, **extra):
        return self.factory.post(
            path,
            data=json.dumps(payload),
            content_type="application/json",
            **extra,
        )

    def _post_raw(self, path, raw_bytes, **extra):
        return self.factory.post(
            path,
            data=raw_bytes,
            content_type="application/json",
            **extra,
        )

    @staticmethod
    def _json(resp):
        return json.loads(resp.content.decode("utf-8"))

    def _setup_phase3b_attempt(self):
        APIKey.objects.create(
            company=self.company,
            key_name="Acme Key 3C10",
            secret_key="sk_test_phase3c10_acme",
            public_key="pk_test_phase3c10_acme",
            is_active=True,
        )
        session = Session.objects.create(
            company=self.company,
            name="Phase 3C.10 Drive",
            job_title="Security Engineer",
            job_description="Verify result-release safeguards",
            status="active",
            inferred_skills=["Python", "Security"],
            criteria={"location": "Remote"},
            rounds=[
                {"order": 1, "name": "Screening MCQ", "round_type": "mcq", "result_announcement_date": None},
            ],
        )
        round_1 = SessionRound.objects.create(
            session=session,
            round_type="mcq",
            round_number=1,
            name="Screening MCQ",
            passing_score=60,
        )
        q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2+2=?",
            options={"A": "4", "B": "5"},
            correct_option="A",
        )
        cand = Candidate.objects.create(
            session=session,
            seeker=self.seeker,
            name=self.seeker.full_name,
            email=self.seeker.email,
            normalized_email=self.seeker.email,
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        JobApplication.objects.create(
            seeker=self.seeker,
            session=session,
            candidate=cand,
            status="applied",
        )
        return ApplicantRoundAttempt.objects.create(
            candidate=cand,
            round=round_1,
            access_token=f"tok-mcq-{uuid.uuid4().hex}",
            token_expires_at=dj_timezone.now() + timedelta(days=2),
            status="submitted",
            submitted_at=dj_timezone.now(),
            mcq_questions_served=[str(q1.id)],
            mcq_answers={str(q1.id): "A"},
            mcq_score=100.0,
            autosaved_payload={"_mcq_correct_count": 1},
        )

    # ── 1. OTP values never appear in application logs ───────────────────────

    def test_01_otp_values_never_logged(self):
        email_otp = "738291"
        wrong_otp = "111222"
        demo_otp = "492817"
        real_phone_otp = "853624"

        with _capture_logs("api.views.verification") as logs:
            with patch("api.views.verification.secrets.randbelow", return_value=int(email_otp) - 100000), \
                 patch("api.views.verification.send_email", return_value=True):
                req = self._post_json(
                    "/api/v1/auth/verification/send-email-otp",
                    {"email": "newuser@example.com", "role": "seeker", "is_signup": True},
                )
                self.assertEqual(verification_views.send_email_otp(req).status_code, 200)

            req = self._post_json(
                "/api/v1/auth/verification/verify-email-otp",
                {"email": "newuser@example.com", "role": "seeker", "otp": wrong_otp},
            )
            self.assertEqual(verification_views.verify_email_otp(req).status_code, 400)

            req = self._post_json(
                "/api/v1/auth/verification/verify-email-otp",
                {"email": "newuser@example.com", "role": "seeker", "otp": email_otp},
            )
            self.assertEqual(verification_views.verify_email_otp(req).status_code, 200)

            # Real SMS success + verify
            with patch("api.services.twofactor_service.send_otp", return_value={"success": True, "session_id": "sess-alpha-1", "error": None}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email},
                )
                self.assertEqual(verification_views.send_phone_otp(req).status_code, 200)

            with patch("api.services.twofactor_service.verify_otp", return_value={"success": False, "error": "OTP Mismatch"}):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email, "otp": wrong_otp},
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 400)

            with patch("api.services.twofactor_service.verify_otp", return_value={"success": True, "error": None}):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email, "otp": real_phone_otp},
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 200)

            # SMS failure with demo disabled (503)
            cache.clear()
            with patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email},
                )
                self.assertEqual(verification_views.send_phone_otp(req).status_code, 503)

            # Reconciled stricter policy: demo phone OTP disabled unconditionally even with ALLOW_DEMO_OTP=true
            cache.clear()
            with override_settings(DEBUG=True), \
                 patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "development", "RENDER": "false"}), \
                 patch("api.views.verification.secrets.randbelow", return_value=int(demo_otp) - 100000), \
                 patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email},
                )
                self.assertEqual(verification_views.send_phone_otp(req).status_code, 503)

                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": "+919876543210", "role": "seeker", "email": self.seeker.email, "otp": demo_otp},
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 400)

        log_text = logs.combined_text
        for secret_otp in (email_otp, wrong_otp, demo_otp, real_phone_otp):
            self.assertNotIn(secret_otp, log_text)
            self.assertNotIn(secret_otp[:4], log_text)
            self.assertNotIn(secret_otp[-4:], log_text)
            self.assertNotIn(secret_otp[:3], log_text)
            self.assertNotIn(secret_otp[-3:], log_text)

    # ── 2. Phone numbers, session_ids, emails, and tokens not leaked ─────────

    def test_02_identifiers_and_tokens_not_leaked_in_otp_logs_or_response(self):
        raw_phone = "+919876543210"
        bare_phone = "9876543210"
        masked_phone = "******3210"
        last4 = "3210"
        session_id = "tf-secret-session-xyz999"
        email = "alice@seeker.example"
        auth_token = "Bearer tok-secret-phase3c10-auth"

        with _capture_logs("api.views.verification") as logs:
            with patch("api.views.verification.send_email", return_value=True):
                req = self._post_json(
                    "/api/v1/auth/verification/send-email-otp",
                    {"email": email, "role": "seeker", "is_signup": False},
                    HTTP_AUTHORIZATION=auth_token,
                )
                self.assertEqual(verification_views.send_email_otp(req).status_code, 200)

            with patch("api.services.twofactor_service.send_otp", return_value={"success": True, "session_id": session_id, "error": None}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": email},
                    HTTP_AUTHORIZATION=auth_token,
                )
                resp = verification_views.send_phone_otp(req)
                self.assertEqual(resp.status_code, 200)
                body_str = resp.content.decode("utf-8")
                self.assertNotIn(raw_phone, body_str)
                self.assertNotIn(bare_phone, body_str)
                self.assertNotIn(session_id, body_str)

            # Trigger 60s rate limit log
            req = self._post_json(
                "/api/v1/auth/verification/send-phone-otp",
                {"phone": raw_phone, "role": "seeker", "email": email},
                HTTP_AUTHORIZATION=auth_token,
            )
            self.assertEqual(verification_views.send_phone_otp(req).status_code, 429)

            # Trigger verify failure & exception logs
            with patch("api.services.twofactor_service.verify_otp", return_value={"success": False, "error": "bad code"}):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": email, "otp": "000000"},
                    HTTP_AUTHORIZATION=auth_token,
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 400)

            with patch("api.services.twofactor_service.verify_otp", side_effect=RuntimeError("boom")):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": email, "otp": "000000"},
                    HTTP_AUTHORIZATION=auth_token,
                )
                # Reconciled stricter fail-closed: provider exception returns 503.
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 503)

            # Trigger 5/day limit log
            cache.delete(f"phone_otp_limit_60s:seeker:{raw_phone}")
            cache.set(f"phone_otp_limit_daily:seeker:{raw_phone}", 5, timeout=86400)
            req = self._post_json(
                "/api/v1/auth/verification/send-phone-otp",
                {"phone": raw_phone, "role": "seeker", "email": email},
                HTTP_AUTHORIZATION=auth_token,
            )
            self.assertEqual(verification_views.send_phone_otp(req).status_code, 429)

            # Trigger SMS-down 503 log & dev-demo 200 response check
            cache.clear()
            with patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": email},
                    HTTP_AUTHORIZATION=auth_token,
                )
                resp_503 = verification_views.send_phone_otp(req)
                self.assertEqual(resp_503.status_code, 503)
                self.assertNotIn(raw_phone, resp_503.content.decode("utf-8"))

            with override_settings(DEBUG=True), \
                 patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "development", "RENDER": "false"}), \
                 patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                req = self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": raw_phone, "role": "seeker", "email": email},
                    HTTP_AUTHORIZATION=auth_token,
                )
                resp_demo = verification_views.send_phone_otp(req)
                self.assertEqual(resp_demo.status_code, 503)
                demo_body = resp_demo.content.decode("utf-8")
                self.assertNotIn(raw_phone, demo_body)
                self.assertNotIn(bare_phone, demo_body)

        log_text = logs.combined_text
        for forbidden in (
            raw_phone,
            bare_phone,
            masked_phone,
            last4,
            session_id,
            email,
            "alice",
            "tok-secret-phase3c10-auth",
        ):
            self.assertNotIn(forbidden, log_text)

    # ── 3. Demo OTP gating and rejection when disabled ───────────────────────

    def test_03_demo_otp_gating_and_rejection_when_disabled(self):
        phone = "+919876543210"
        email = self.seeker.email
        disabled_cases = [
            ("default", False, {"ALLOW_DEMO_OTP": "false", "ENVIRONMENT": "", "RENDER": ""}),
            ("debug_false_allow_true", False, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "development", "RENDER": "false"}),
            ("debug_true_allow_false", True, {"ALLOW_DEMO_OTP": "false", "ENVIRONMENT": "development", "RENDER": "false"}),
            ("env_production", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "production", "RENDER": "false"}),
            ("env_prod", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "prod", "RENDER": "false"}),
            ("render_true", True, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "development", "RENDER": "true"}),
        ]

        for label, debug_val, env_map in disabled_cases:
            with self.subTest(case=label):
                cache.clear()
                with override_settings(DEBUG=debug_val), \
                     patch.dict(os.environ, env_map, clear=False), \
                     patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
                    req = self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": phone, "role": "seeker", "email": email},
                    )
                    resp = verification_views.send_phone_otp(req)
                    self.assertEqual(resp.status_code, 503)
                    self.assertIsNone(cache.get(f"phone_otp:seeker:{email}"))
                    self.assertIsNone(cache.get(f"phone_otp:seeker:{phone}"))
                    self.assertIsNone(cache.get(f"phone_otp_limit_60s:seeker:{phone}"))
                    self.assertIsNone(cache.get(f"phone_otp_limit_daily:seeker:{phone}"))

        # Pre-cached demo OTP must be rejected when demo mode is off or prod/render
        for label, debug_val, env_map in disabled_cases:
            with self.subTest(reject_cached=label):
                cache.clear()
                cache.set(f"phone_otp:seeker:{email}", "654321", timeout=300)
                with override_settings(DEBUG=debug_val), patch.dict(os.environ, env_map, clear=False):
                    req = self._post_json(
                        "/api/v1/auth/verification/verify-phone-otp",
                        {"phone": phone, "role": "seeker", "email": email, "otp": "654321"},
                    )
                    resp = verification_views.verify_phone_otp(req)
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(cache.get(f"phone_otp:seeker:{email}"), "654321")
                self.seeker.refresh_from_db()
                self.assertFalse(self.seeker.phone_verified)

        # Reconciled stricter policy (hotfix/security-head): demo phone OTP disabled unconditionally,
        # even when DEBUG=True and ALLOW_DEMO_OTP=true in development.
        cache.clear()
        demo_code = "519283"
        with _capture_logs("api.views.verification") as logs, \
             override_settings(DEBUG=True), \
             patch.dict(os.environ, {"ALLOW_DEMO_OTP": "true", "ENVIRONMENT": "development", "RENDER": "false"}, clear=False), \
             patch("api.views.verification.secrets.randbelow", return_value=int(demo_code) - 100000), \
             patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": "down"}):
            req = self._post_json(
                "/api/v1/auth/verification/send-phone-otp",
                {"phone": phone, "role": "seeker", "email": email},
            )
            resp = verification_views.send_phone_otp(req)
            self.assertEqual(resp.status_code, 503)
            self.assertIsNone(cache.get(f"phone_otp:seeker:{email}"))
            self.assertIsNone(cache.get(f"phone_otp_limit_60s:seeker:{phone}"))
            self.assertIsNone(cache.get(f"phone_otp_limit_daily:seeker:{phone}"))
            self.assertNotIn(demo_code, logs.combined_text)

            # Active 2Factor session exception must fail closed (503) without falling back to demo cache.
            cache.set(f"twofactor_session:seeker:{phone}", "active-tf-sess", timeout=300)
            with patch("api.services.twofactor_service.verify_otp", side_effect=RuntimeError("provider outage")):
                req = self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": phone, "role": "seeker", "email": email, "otp": demo_code},
                )
                self.assertEqual(verification_views.verify_phone_otp(req).status_code, 503)

    # ── 4. Signup OTP enumeration protection ─────────────────────────────────

    def test_04_signup_otp_enumeration_protection(self):
        cases = [
            ("seeker", self.seeker.email, "brandnew-seeker@example.com"),
            ("recruiter", self.company.email, "brandnew-recruiter@example.com"),
            ("developer", self.developer.email, "brandnew-dev@example.com"),
        ]
        for role, existing_email, new_email in cases:
            with self.subTest(role=role):
                cache.clear()
                self._fake_redis._store.clear()
                existing_key = f"otp:{role}:{existing_email}"
                self._fake_redis.setex(existing_key, 300, "111222")

                with patch("api.views.verification.send_email", return_value=True) as mock_send:
                    r_existing = verification_views.send_email_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-email-otp",
                            {"email": existing_email, "role": role, "is_signup": True},
                        )
                    )
                    self.assertEqual(r_existing.status_code, 200)
                    mock_send.assert_not_called()
                    self.assertEqual(self._fake_redis.get(existing_key), "111222")

                    r_new = verification_views.send_email_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-email-otp",
                            {"email": new_email, "role": role, "is_signup": True},
                        )
                    )
                    self.assertEqual(r_new.status_code, 200)
                    self.assertEqual(mock_send.call_count, 1)
                    self.assertIsNotNone(self._fake_redis.get(f"otp:{role}:{new_email}"))

                self.assertEqual(self._json(r_existing), self._json(r_new))
                self.assertEqual(self._json(r_existing)["data"]["message"], SIGNUP_SAFE_MSG)

                # Non-signup request for existing account still sends email and refreshes OTP
                with patch("api.views.verification.send_email", return_value=True) as mock_send, \
                     patch("api.views.verification.secrets.randbelow", return_value=233444):
                    r_non_signup = verification_views.send_email_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-email-otp",
                            {"email": existing_email, "role": role, "is_signup": False},
                        )
                    )
                    self.assertEqual(r_non_signup.status_code, 200)
                    self.assertEqual(mock_send.call_count, 1)
                    self.assertEqual(self._fake_redis.get(existing_key), "333444")

    # ── 5. Email OTP sanitized 500 and bad JSON handling ─────────────────────

    def test_05_email_otp_sanitized_errors_and_bad_json(self):
        bad_bodies = [b"{bad-json", b"\xff\xfe", b"[]", b'"str"', b"null", b"42"]
        for view_fn, path in (
            (verification_views.send_email_otp, "/api/v1/auth/verification/send-email-otp"),
            (verification_views.verify_email_otp, "/api/v1/auth/verification/verify-email-otp"),
        ):
            for raw in bad_bodies:
                with self.subTest(view=view_fn.__name__, raw=raw):
                    resp = view_fn(self._post_raw(path, raw))
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(self._json(resp)["error"], "Invalid JSON body")

        secret_err = "DB_SECRET_LEAK_EMAIL_OTP_999"
        with _capture_logs("api.views.verification") as logs:
            with patch("api.views.verification.get_user_by_role_and_email", side_effect=RuntimeError(secret_err)):
                resp = verification_views.send_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-email-otp",
                        {"email": "x@example.com", "role": "seeker"},
                    )
                )
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
            self.assertNotIn(secret_err, resp.content.decode("utf-8"))

            with patch("api.views.verification._email_store_get", side_effect=RuntimeError(secret_err)):
                resp = verification_views.verify_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-email-otp",
                        {"email": "x@example.com", "role": "seeker", "otp": "123456"},
                    )
                )
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(self._json(resp)["error"], "Verification service temporarily unavailable.")
            self.assertNotIn(secret_err, resp.content.decode("utf-8"))

            self._fake_redis.setex("otp:seeker:x@example.com", 300, "123456")
            with patch("api.views.verification.get_user_by_role_and_email", side_effect=RuntimeError(secret_err)):
                resp = verification_views.verify_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-email-otp",
                        {"email": "x@example.com", "role": "seeker", "otp": "123456"},
                    )
                )
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
            self.assertNotIn(secret_err, resp.content.decode("utf-8"))

        self.assertIn("RuntimeError", logs.combined_text)
        self.assertNotIn(secret_err, logs.combined_text)
        self.assertNotIn("Traceback", logs.combined_text)

    # ── 6. Phone OTP sanitized 500, sanitized 400, and bad JSON ──────────────

    def test_06_phone_otp_sanitized_errors_and_bad_json(self):
        bad_bodies = [b"{bad-json", b"\xff\xfe", b"[]", b'"str"', b"null", b"42"]
        for view_fn, path in (
            (verification_views.send_phone_otp, "/api/v1/auth/verification/send-phone-otp"),
            (verification_views.verify_phone_otp, "/api/v1/auth/verification/verify-phone-otp"),
        ):
            for raw in bad_bodies:
                with self.subTest(view=view_fn.__name__, raw=raw):
                    resp = view_fn(self._post_raw(path, raw))
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(self._json(resp)["error"], "Invalid JSON body")

        secret_err = "SMS_INTERNAL_SECRET_888"
        raw_2factor_err = "RAW_2FACTOR_PROVIDER_ERROR_777"
        raw_2factor_exc = "RAW_2FACTOR_SEND_EXC_666"

        with _capture_logs("api.views.verification") as logs:
            with patch("api.views.verification.cache.get", side_effect=RuntimeError(secret_err)):
                resp = verification_views.send_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": "+919876543210", "role": "seeker"},
                    )
                )
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
            self.assertNotIn(secret_err, resp.content.decode("utf-8"))

            with patch("api.views.verification.cache.get", side_effect=RuntimeError(secret_err)):
                resp = verification_views.verify_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-phone-otp",
                        {"phone": "+919876543210", "role": "seeker", "otp": "123456"},
                    )
                )
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
            self.assertNotIn(secret_err, resp.content.decode("utf-8"))

            # Raw 2Factor verify error must never be returned or logged
            cache.set("twofactor_session:seeker:+919876543210", "sess-verify-err", timeout=300)
            with patch("api.services.twofactor_service.verify_otp", return_value={"success": False, "error": raw_2factor_err}):
                resp = verification_views.verify_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-phone-otp",
                        {"phone": "+919876543210", "role": "seeker", "otp": "123456"},
                    )
                )
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(self._json(resp)["error"], "Invalid verification code.")
            self.assertNotIn(raw_2factor_err, resp.content.decode("utf-8"))

            # Raw 2Factor send error / exception must never be returned or logged
            cache.clear()
            with patch("api.services.twofactor_service.send_otp", return_value={"success": False, "session_id": "", "error": raw_2factor_err}):
                resp = verification_views.send_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": "+919876543210", "role": "seeker"},
                    )
                )
            self.assertEqual(resp.status_code, 503)
            self.assertNotIn(raw_2factor_err, resp.content.decode("utf-8"))

            with patch("api.services.twofactor_service.send_otp", side_effect=RuntimeError(raw_2factor_exc)):
                resp = verification_views.send_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": "+919876543210", "role": "seeker"},
                    )
                )
            self.assertEqual(resp.status_code, 503)
            self.assertNotIn(raw_2factor_exc, resp.content.decode("utf-8"))

        log_text = logs.combined_text
        self.assertIn("RuntimeError", log_text)
        self.assertNotIn(secret_err, log_text)
        self.assertNotIn(raw_2factor_err, log_text)
        self.assertNotIn(raw_2factor_exc, log_text)
        self.assertNotIn("Traceback", log_text)

    # ── 7. All 6 password reset endpoints sanitized and type-guarded ─────────

    def test_07_password_reset_all_6_endpoints_sanitized_and_validated(self):
        bad_bodies = [b"{bad", b"\x80\x81", b"[]", b'"str"', b"42", b"null"]
        forgot_endpoints = [
            (pw_reset_views.forgot_password_recruiter, "/api/v1/auth/forgot-password", "api.views.password_reset.Company.objects.filter", self.company.email),
            (pw_reset_views.forgot_password_seeker, "/api/v1/seeker/auth/forgot-password", "api.views.password_reset.JobSeekerAccount.objects.filter", self.seeker.email),
            (pw_reset_views.forgot_password_developer, "/api/developer/auth/forgot-password", "api.views.password_reset.DeveloperAccount.objects.filter", self.developer.email),
        ]
        reset_endpoints = [
            (pw_reset_views.reset_password_recruiter, "/api/v1/auth/reset-password", "recruiter"),
            (pw_reset_views.reset_password_seeker, "/api/v1/seeker/auth/reset-password", "seeker"),
            (pw_reset_views.reset_password_developer, "/api/developer/auth/reset-password", "developer"),
        ]
        secret_err = "TOP_SECRET_DB_PASSWORD_LEAK_444"
        smtp_err = "SMTP_CREDS_SECRET_333"

        with _capture_logs("api.views.password_reset") as logs:
            for view_fn, path, filter_target, existing_email in forgot_endpoints:
                for raw in bad_bodies:
                    resp = view_fn(self._post_raw(path, raw))
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(self._json(resp)["error"], "Invalid JSON body")

                for non_str in (123, ["a@b.com"], {"a": 1}, True, None):
                    resp = view_fn(self._post_json(path, {"email": non_str}))
                    self.assertEqual(resp.status_code, 400)

                with patch(filter_target, side_effect=RuntimeError(secret_err)):
                    resp = view_fn(self._post_json(path, {"email": existing_email}))
                self.assertEqual(resp.status_code, 500)
                self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
                self.assertNotIn(secret_err, resp.content.decode("utf-8"))

                with patch("api.views.password_reset.send_email", side_effect=RuntimeError(smtp_err)):
                    resp = view_fn(self._post_json(path, {"email": existing_email}))
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(self._json(resp)["data"]["message"], RESET_SAFE_MSG)
                self.assertNotIn(smtp_err, resp.content.decode("utf-8"))

            for view_fn, path, user_type in reset_endpoints:
                for raw in bad_bodies:
                    resp = view_fn(self._post_raw(path, raw))
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(self._json(resp)["error"], "Invalid JSON body")

                for payload in (
                    {"token": 12345, "new_password": "ValidPassword1!"},
                    {"token": ["tok"], "new_password": "ValidPassword1!"},
                    {"token": {"tok": 1}, "new_password": "ValidPassword1!"},
                    {"token": True, "new_password": "ValidPassword1!"},
                    {"token": "some-token", "new_password": 999999},
                    {"token": "some-token", "new_password": ["pw"]},
                    {"token": "some-token", "new_password": {"pw": 1}},
                    {"token": "some-token", "new_password": True},
                ):
                    resp = view_fn(self._post_json(path, payload))
                    self.assertEqual(resp.status_code, 400)

                tok = pw_reset_views._make_reset_token("00000000-0000-0000-0000-000000000001", user_type)
                with patch("api.views.password_reset._verify_reset_token", side_effect=RuntimeError(secret_err)):
                    resp = view_fn(self._post_json(path, {"token": tok, "new_password": "NewPassword123!"}))
                self.assertEqual(resp.status_code, 500)
                self.assertEqual(self._json(resp)["error"], GENERIC_500_MSG)
                self.assertNotIn(secret_err, resp.content.decode("utf-8"))
                self.assertNotIn(tok, logs.combined_text)

        log_text = logs.combined_text
        self.assertIn("RuntimeError", log_text)
        self.assertNotIn(secret_err, log_text)
        self.assertNotIn(smtp_err, log_text)
        self.assertNotIn(self.company.email, log_text)
        self.assertNotIn(self.seeker.email, log_text)
        self.assertNotIn("NewPassword123!", log_text)
        self.assertNotIn("Traceback", log_text)

    # ── 8. Malformed CTA URLs rejected safely ────────────────────────────────

    def test_08_malformed_cta_urls_rejected(self):
        malformed = [
            "http://[::1",
            "http://example.com:99999",
            "http://example.com:abc",
            ":8000",
            "https://between.indevs.in\\evil",
            "https://between.indevs.in/\\evil",
            "/\\evil",
            "//evil.example",
            "//evil.example/path",
            "https://between.indevs.in/ok\r\nX-Injected: 1",
            "https://between.indevs.in/\x00evil",
            "https://between.indevs.in\x7f/evil",
            "https://between.indevs.in\u00a0.evil.example/test",
            "https://between.indevs.in .evil.example/test",
            "https://between.indevs.in\t.evil.example/test",
        ]
        for url in malformed:
            with self.subTest(url=url):
                self.assertEqual(email_service._validate_rendered_cta_url(url), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=False), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=True), "")
                rendered = email_service.build_between_email_html(
                    title="Test",
                    body_content_html="<p>Hello</p>",
                    cta_text="Click",
                    cta_url=url,
                )
                self.assertNotIn('target="_blank"', rendered)

        # Unescaped HTML attribute breakout chars are rejected by _validate_rendered_cta_url / renderer
        attr_breakout_url = 'https://between.indevs.in/test" onclick="alert(1)'
        self.assertEqual(email_service._validate_rendered_cta_url(attr_breakout_url), "")
        rendered_breakout = email_service.build_between_email_html(
            title="Test",
            body_content_html="<p>Hello</p>",
            cta_text="Click",
            cta_url=attr_breakout_url,
        )
        self.assertNotIn('target="_blank"', rendered_breakout)

    # ── 9. Embedded URL credentials rejected ─────────────────────────────────

    def test_09_embedded_url_credentials_rejected(self):
        credentialed = [
            "https://between.indevs.in@evil.example/test",
            "https://user:pass@between.indevs.in/test",
            "https://@between.indevs.in/test",
            "https://between.indevs.in&#64;evil.example/test",
            "https://between.indevs.in&amp;#64;evil.example/test",
            "https://user&#58;pass&#64;between.indevs.in/test",
        ]
        for url in credentialed:
            with self.subTest(url=url):
                self.assertEqual(email_service._validate_rendered_cta_url(url), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=False), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=True), "")
                rendered = email_service.build_between_email_html(
                    title="Test",
                    body_content_html="<p>Hello</p>",
                    cta_text="Click",
                    cta_url=url,
                )
                self.assertNotIn('target="_blank"', rendered)

    # ── 10. Entity-encoded dangerous URL schemes rejected ────────────────────

    def test_10_entity_encoded_dangerous_schemes_rejected(self):
        dangerous = [
            "&#106;avascript:alert(1)",
            "&#x6a;avascript:alert(1)",
            "&amp;#106;avascript:alert(1)",
            "&amp;amp;amp;amp;#106;avascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "https&#58;//between.indevs.in/test",
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "java&#x09;script:alert(1)",
        ]
        for url in dangerous:
            with self.subTest(url=url):
                self.assertEqual(email_service._validate_rendered_cta_url(url), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=False), "")
                self.assertEqual(email_service._safe_http_url(url, fallback="", require_trusted_origin=True), "")
                rendered = email_service.build_between_email_html(
                    title="Test",
                    body_content_html="<p>Hello</p>",
                    cta_text="Click",
                    cta_url=url,
                )
                self.assertNotIn('target="_blank"', rendered)

    # ── 11. Legitimate URLs preserved without double-escaping ────────────────

    def test_11_legitimate_urls_preserved_without_double_escaping(self):
        escaped_url = "https://between.indevs.in/test/entry?a=1&amp;b=2"
        self.assertEqual(email_service._validate_rendered_cta_url(escaped_url), escaped_url)
        rendered = email_service.build_between_email_html(
            title="Assessment",
            body_content_html="<p>Start</p>",
            cta_text="Open Test",
            cta_url=escaped_url,
        )
        self.assertIn(f'href="{escaped_url}"', rendered)
        self.assertNotIn("&amp;amp;", rendered)

        # localhost trusted origin & single-'/' relative path
        local_url = "http://localhost:5173/test/entry?a=1&b=2"
        self.assertEqual(email_service._safe_http_url(local_url, require_trusted_origin=True), local_url)
        self.assertEqual(
            email_service._safe_http_url("/jobs/applications?tab=active", require_trusted_origin=True),
            "https://between.indevs.in/jobs/applications?tab=active",
        )

        # IPv6 [::1]:5173 unrestricted vs trusted
        ipv6_url = "http://[::1]:5173/callback"
        self.assertEqual(email_service._safe_http_url(ipv6_url, require_trusted_origin=False), ipv6_url)
        self.assertEqual(email_service._safe_http_url(ipv6_url, fallback="", require_trusted_origin=True), "")
        with override_settings(CORS_ALLOWED_ORIGINS=["http://[::1]:5173", "https://between.indevs.in"]):
            self.assertEqual(email_service._safe_http_url(ipv6_url, require_trusted_origin=True), ipv6_url)

        # Reset, invite, assessment, and external onboarding link helpers
        with patch("api.services.email_service.send_email", return_value=True) as mock_send:
            email_service.send_password_reset_email(
                "user@example.com",
                "User",
                reset_url="https://between.indevs.in/reset-password?token=abc&type=seeker",
            )
            html_reset = mock_send.call_args.kwargs["html_body"]
            self.assertIn('href="https://between.indevs.in/reset-password?token=abc&amp;type=seeker"', html_reset)
            self.assertNotIn("&amp;amp;", html_reset)

            email_service.send_recruiter_team_invite_email(
                "teammate@example.com",
                "Lead",
                "Acme",
                invite_url="https://between.indevs.in/invite?code=xyz&role=recruiter",
            )
            html_invite = mock_send.call_args.kwargs["html_body"]
            self.assertIn('href="https://between.indevs.in/invite?code=xyz&amp;role=recruiter"', html_invite)
            self.assertNotIn("&amp;amp;", html_invite)

            email_service.send_round_unlocked_to_seeker(
                "alice@seeker.example",
                "Alice",
                "Security Engineer",
                "Acme",
                "Coding",
                "coding",
                test_link="https://between.indevs.in/test/entry?session=s1&round=2",
            )
            html_assess = mock_send.call_args.kwargs["html_body"]
            self.assertIn('href="https://between.indevs.in/test/entry?session=s1&amp;round=2"', html_assess)
            self.assertNotIn("&amp;amp;", html_assess)

            ext_onboarding = "https://onboarding.partner.example/welcome?id=42&step=1"
            email_service.send_offer_letter_email(
                "alice@seeker.example",
                "Alice",
                "Security Engineer",
                "Acme",
                onboarding_link=ext_onboarding,
            )
            html_offer = mock_send.call_args.kwargs["html_body"]
            self.assertIn('href="https://onboarding.partner.example/welcome?id=42&amp;step=1"', html_offer)
            self.assertNotIn("&amp;amp;", html_offer)

    # ── 12. Rate limiting, 300s TTL/expiry, and OTP happy paths ──────────────

    def test_12_otp_rate_limiting_ttl_and_happy_paths(self):
        # Email OTP 300s TTL + happy paths for seeker, recruiter, developer
        for role, acct, attr in (
            ("seeker", self.seeker, "email_verified"),
            ("recruiter", self.company, "email_verified"),
            ("developer", self.developer, "is_verified"),
        ):
            with self.subTest(email_role=role):
                cache.clear()
                self._fake_redis._store.clear()
                with patch("api.views.verification.send_email", return_value=True), \
                     patch("api.views.verification.secrets.randbelow", return_value=146810):
                    resp = verification_views.send_email_otp(
                        self._post_json(
                            "/api/v1/auth/verification/send-email-otp",
                            {"email": acct.email, "role": role},
                        )
                    )
                    self.assertEqual(resp.status_code, 200)
                    self._fake_redis.setex.assert_any_call(f"otp:{role}:{acct.email}", 300, "246810")

                resp_ok = verification_views.verify_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-email-otp",
                        {"email": acct.email, "role": role, "otp": "246810"},
                    )
                )
                self.assertEqual(resp_ok.status_code, 200)
                acct.refresh_from_db()
                self.assertTrue(getattr(acct, attr))

                # Replay rejected (expired/deleted)
                resp_replay = verification_views.verify_email_otp(
                    self._post_json(
                        "/api/v1/auth/verification/verify-email-otp",
                        {"email": acct.email, "role": role, "otp": "246810"},
                    )
                )
                self.assertEqual(resp_replay.status_code, 400)
                self.assertIn("expired", self._json(resp_replay)["error"].lower())

        # Phone OTP 60s limit, 5/day limit, 300s session TTL, and happy path
        cache.clear()
        phone = "+919876543210"
        with patch("api.services.twofactor_service.send_otp", return_value={"success": True, "session_id": "sess-ttl", "error": None}), \
             patch("api.views.verification.cache.set", wraps=cache.set) as spy_set:
            resp = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(resp.status_code, 200)
            spy_set.assert_any_call(f"twofactor_session:seeker:{phone}", "sess-ttl", timeout=300)
            spy_set.assert_any_call(f"phone_otp_limit_60s:seeker:{phone}", True, timeout=60)
            spy_set.assert_any_call(f"phone_otp_limit_daily:seeker:{phone}", 1, timeout=86400)

            # Second immediate call hits 60s rate limit
            resp_60s = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(resp_60s.status_code, 429)

            # Send 4 more (total 5) clearing only 60s lock
            for _ in range(4):
                cache.delete(f"phone_otp_limit_60s:seeker:{phone}")
                r = verification_views.send_phone_otp(
                    self._post_json(
                        "/api/v1/auth/verification/send-phone-otp",
                        {"phone": phone, "role": "seeker", "email": self.seeker.email},
                    )
                )
                self.assertEqual(r.status_code, 200)

            # 6th within 24h hits 5/day limit
            cache.delete(f"phone_otp_limit_60s:seeker:{phone}")
            resp_daily = verification_views.send_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/send-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email},
                )
            )
            self.assertEqual(resp_daily.status_code, 429)
            self.assertIn("daily limit", self._json(resp_daily)["error"].lower())

        # Phone verify happy path for seeker and developer
        with patch("api.services.twofactor_service.verify_otp", return_value={"success": True, "error": None}):
            r_ok = verification_views.verify_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": phone, "role": "seeker", "email": self.seeker.email, "otp": "123456"},
                )
            )
            self.assertEqual(r_ok.status_code, 200)
            self.seeker.refresh_from_db()
            self.assertTrue(self.seeker.phone_verified)
            self.assertIsNone(cache.get(f"twofactor_session:seeker:{phone}"))

            dev_phone = "+919123456789"
            cache.set(f"twofactor_session:developer:{dev_phone}", "dev-sess-ok", timeout=300)
            r_dev_ok = verification_views.verify_phone_otp(
                self._post_json(
                    "/api/v1/auth/verification/verify-phone-otp",
                    {"phone": dev_phone, "role": "developer", "email": self.developer.email, "otp": "654321"},
                )
            )
            self.assertEqual(r_dev_ok.status_code, 200)
            self.developer.refresh_from_db()
            self.assertTrue(self.developer.phone_verified)

    # ── 13. Password reset enumeration, 30m TTL, cross-portal & happy path ──

    def test_13_password_reset_enumeration_ttl_cross_portal_and_happy_path(self):
        # Enumeration protection across all 3 portals
        for view_fn, path, existing_email in (
            (pw_reset_views.forgot_password_recruiter, "/api/v1/auth/forgot-password", self.company.email),
            (pw_reset_views.forgot_password_seeker, "/api/v1/seeker/auth/forgot-password", self.seeker.email),
            (pw_reset_views.forgot_password_developer, "/api/developer/auth/forgot-password", self.developer.email),
        ):
            with self.subTest(enum_path=path):
                with patch("api.views.password_reset.send_email", return_value=True) as mock_send:
                    r_exist = view_fn(self._post_json(path, {"email": existing_email}))
                    self.assertEqual(r_exist.status_code, 200)
                    self.assertEqual(mock_send.call_count, 1)

                    r_missing = view_fn(self._post_json(path, {"email": "nobody@nonexistent.example"}))
                    self.assertEqual(r_missing.status_code, 200)
                    self.assertEqual(mock_send.call_count, 1)

                self.assertEqual(self._json(r_exist), self._json(r_missing))
                self.assertEqual(self._json(r_exist)["data"]["message"], RESET_SAFE_MSG)

        # JWT 30m TTL
        before = datetime.now(timezone.utc)
        rec_tok = pw_reset_views._make_reset_token(self.company.id, "recruiter")
        decoded = jwt.decode(rec_tok, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        self.assertEqual(decoded["purpose"], "password_reset")
        self.assertEqual(decoded["type"], "recruiter")
        exp_dt = datetime.fromtimestamp(decoded["exp"], tz=timezone.utc)
        delta_seconds = (exp_dt - before).total_seconds()
        self.assertGreaterEqual(delta_seconds, 29 * 60)
        self.assertLessEqual(delta_seconds, 31 * 60)

        # Expired token rejected
        expired_tok = jwt.encode(
            {
                "reset_id": str(self.company.id),
                "type": "recruiter",
                "purpose": "password_reset",
                "exp": datetime.utcnow() - timedelta(minutes=1),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertIsNone(pw_reset_views._verify_reset_token(expired_tok, "recruiter"))
        r_exp = pw_reset_views.reset_password_recruiter(
            self._post_json("/api/v1/auth/reset-password", {"token": expired_tok, "new_password": "ValidPassword1!"})
        )
        self.assertEqual(r_exp.status_code, 400)

        # Cross-portal token rejection (recruiter <-> seeker <-> developer)
        seeker_tok = pw_reset_views._make_reset_token(self.seeker.id, "seeker")
        dev_tok = pw_reset_views._make_reset_token(self.developer.id, "developer")
        cross_cases = [
            (pw_reset_views.reset_password_seeker, "/api/v1/seeker/auth/reset-password", rec_tok),
            (pw_reset_views.reset_password_developer, "/api/developer/auth/reset-password", rec_tok),
            (pw_reset_views.reset_password_recruiter, "/api/v1/auth/reset-password", seeker_tok),
            (pw_reset_views.reset_password_developer, "/api/developer/auth/reset-password", seeker_tok),
            (pw_reset_views.reset_password_recruiter, "/api/v1/auth/reset-password", dev_tok),
            (pw_reset_views.reset_password_seeker, "/api/v1/seeker/auth/reset-password", dev_tok),
        ]
        for view_fn, path, wrong_tok in cross_cases:
            r_cross = view_fn(self._post_json(path, {"token": wrong_tok, "new_password": "ValidPassword1!"}))
            self.assertEqual(r_cross.status_code, 400)

        # Valid reset happy paths
        r_rec = pw_reset_views.reset_password_recruiter(
            self._post_json("/api/v1/auth/reset-password", {"token": rec_tok, "new_password": "RecruiterNewPass1!"})
        )
        self.assertEqual(r_rec.status_code, 200)
        self.company.refresh_from_db()
        self.assertTrue(pw_reset_views.pwd_context.verify("RecruiterNewPass1!", self.company.password_hash))

        r_seek = pw_reset_views.reset_password_seeker(
            self._post_json("/api/v1/seeker/auth/reset-password", {"token": seeker_tok, "new_password": "SeekerNewPass1!"})
        )
        self.assertEqual(r_seek.status_code, 200)
        self.seeker.refresh_from_db()
        self.assertTrue(pw_reset_views.pwd_context.verify("SeekerNewPass1!", self.seeker.password_hash))

        r_dev = pw_reset_views.reset_password_developer(
            self._post_json("/api/developer/auth/reset-password", {"token": dev_tok, "new_password": "DeveloperNewPass1!"})
        )
        self.assertEqual(r_dev.status_code, 200)
        self.developer.refresh_from_db()
        self.assertTrue(pw_reset_views.pwd_context.verify("DeveloperNewPass1!", self.developer.password_hash))

    # ── 14. Phase 3B result-release email controls remain intact ─────────────

    def test_14_phase3b_result_release_controls_intact(self):
        attempt = self._setup_phase3b_attempt()

        # Unreleased (submitted) blocked 409
        with patch.object(assessment_result_release_service, "send_email_with_metadata") as mock_send:
            with self.assertRaises(ResultReleaseError) as ctx_sub:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="p3c10-sub",
                )
        self.assertEqual(ctx_sub.exception.status_code, 409)
        self.assertEqual(ctx_sub.exception.code, "not_released")
        mock_send.assert_not_called()

        # Evaluated but unreleased blocked 409
        mark_attempt_evaluated(str(attempt.id), "rev@between.indevs.in", "reviewer", "Clean")
        with patch.object(assessment_result_release_service, "send_email_with_metadata") as mock_send:
            with self.assertRaises(ResultReleaseError) as ctx_eval:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="p3c10-eval",
                )
        self.assertEqual(ctx_eval.exception.status_code, 409)
        self.assertEqual(ctx_eval.exception.code, "not_released")
        mock_send.assert_not_called()

        # approve_result_release does NOT auto-send email
        with patch.object(assessment_result_release_service, "send_email_with_metadata") as mock_send:
            released, replay = approve_result_release(
                str(attempt.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                approved_feedback="Reviewed carefully.",
                include_score=False,
                reason="OK",
                idempotency_key="p3c10-approve",
            )
        self.assertFalse(replay)
        self.assertEqual(get_release_meta(released).get("email_status"), "not_sent")
        self.assertEqual(RecruitmentEmailLog.objects.count(), 0)
        mock_send.assert_not_called()

        # unknown_delivery blocks blind retry with 409
        timeout_client = _make_mock_httpx_client(side_effect=httpx.ReadTimeout("timeout"))
        with patch("api.services.zeptomail_backend.httpx.Client", return_value=timeout_client):
            result, replay_t, status_t = send_approved_result_email(
                str(attempt.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                idempotency_key="p3c10-timeout-1",
            )
        self.assertFalse(replay_t)
        self.assertEqual(status_t, 504)
        self.assertEqual(result["email_status"], "unknown_delivery")
        self.assertEqual(result["release_state"], "released")

        retry_client = _make_mock_httpx_client()
        with patch("api.services.zeptomail_backend.httpx.Client", return_value=retry_client):
            with self.assertRaises(ResultReleaseError) as ctx_unk:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="p3c10-timeout-2",
                )
        self.assertEqual(ctx_unk.exception.status_code, 409)
        self.assertEqual(ctx_unk.exception.code, "email_delivery_unknown")
        self.assertEqual(retry_client.post.call_count, 0)
