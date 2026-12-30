"""
Phase 3D Agent 4 — API Error Disclosure, Debug Endpoints & Input Validation Tests
─────────────────────────────────────────────────────────────────────────────────
Runs strictly against isolated in-memory SQLite (:memory:) with LocMemCache and
mocked Redis / LLM / OAuth / Razorpay / HTTP clients (zero Neon DB, zero real
emails, zero external network traffic).
"""

import json
import logging
import sys
import unittest
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.db import connections
from django.test import RequestFactory, override_settings
from django.utils import timezone as dj_timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    Company,
    DeveloperAccount,
    DeveloperAPIKey,
    EmbedToken,
    JobSeekerAccount,
    ResumeDraft,
    ResumeVersion,
    Review,
    Session,
    SupportTicket,
    Webhook,
)
from api.views import (
    admin_views,
    apikey_auth,
    chat,
    companies,
    export,
    github_auth,
    google_auth,
    ingest,
    jobs,
    parse,
    recruiter_auth,
    recruiter_billing,
    reviews,
    seeker_auth,
    seeker_billing,
    seeker_resume,
    seeker_resume_builder,
    sessions,
)
from api.views.developer import (
    auth as dev_auth,
    billing as dev_billing,
    embed as dev_embed,
    keys as dev_keys,
    usage as dev_usage,
    webhooks as dev_webhooks,
)

SECRET_ERR = "SECRET_DB_ERR_XYZ"
GENERIC_500 = "An internal error occurred."


class _ListLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    @property
    def combined_text(self):
        fmt = logging.Formatter("%(name)s:%(levelname)s:%(message)s")
        parts = []
        for rec in self.records:
            parts.append(fmt.format(rec))
            if rec.exc_info:
                parts.append(fmt.formatException(rec.exc_info))
        return "\n".join(parts)


def _capture_logs(*logger_names):
    class _Ctx:
        def __init__(self, names):
            self.names = names
            self.handler = _ListLogHandler()
            self._saved = []

        def __enter__(self):
            for n in self.names:
                lgr = logging.getLogger(n)
                self._saved.append((lgr, lgr.level, lgr.propagate))
                lgr.setLevel(logging.DEBUG)
                lgr.propagate = False
                lgr.addHandler(self.handler)
            return self.handler

        def __exit__(self, exc_type, exc, tb):
            for lgr, old_lvl, old_prop in self._saved:
                lgr.removeHandler(self.handler)
                lgr.setLevel(old_lvl)
                lgr.propagate = old_prop
            return False

    return _Ctx(logger_names)


def _make_jwt(extra_claims):
    payload = {
        "exp": dj_timezone.now() + timedelta(minutes=30),
        **extra_claims,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _make_redis_mock():
    m = MagicMock()
    m.exists.return_value = 0
    m.get.return_value = None
    m.setex.return_value = True
    m.incr.return_value = 1
    m.expire.return_value = True
    m.ttl.return_value = 60
    m.delete.return_value = 1
    m.ping.side_effect = RuntimeError(SECRET_ERR)
    return m


class Phase3DAgent4ErrorsDebugTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        vendor = connections["default"].vendor
        db_name = str(connections["default"].settings_dict.get("NAME"))
        if vendor != "sqlite" or db_name != ":memory:":
            raise AssertionError(
                f"Refusing to run Phase 3D Agent 4 tests outside SQLite :memory: "
                f"(got vendor={vendor!r}, NAME={db_name!r})"
            )
        cls.factory = RequestFactory()
        cls._settings_override = override_settings(
            DEBUG=False,
            CACHES={
                "default": {
                    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                    "LOCATION": "phase3d-agent4-cache",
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
        self.redis_mock = _make_redis_mock()
        for target in ("api.decorators.redis_client", "api.views.recruiter_auth.redis_client",
                       "api.views.seeker_auth.redis_client", "api.views.admin_views.redis_client"):
            p = patch(target, self.redis_mock)
            p.start()
            self.addCleanup(p.stop)

        self.company = Company.objects.create(
            name="Acme Corp",
            email="recruiter@acme.example",
            password_hash="hash-not-real",
            email_verified=True,
            is_active=True,
            tier="free",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Main Key",
            secret_key="vish_live_testkey_phase3d_a4",
            public_key="vish_pub_testkey_phase3d_a4",
            environment="production",
            is_active=True,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Alice Seeker",
            email="alice@seeker.example",
            password_hash="hash-not-real",
            email_verified=True,
            phone_verified=True,
            is_active=True,
            tier="premium",
            resume_data={"name": "Alice", "skills": ["Python"], "experience": []},
        )
        self.dev = DeveloperAccount.objects.create(
            company_name="Dev Co",
            full_name="Dev Person",
            email="dev@devco.example",
            password_hash="hash-not-real",
            is_verified=True,
            tier="business",
        )
        self.dev_key = DeveloperAPIKey.objects.create(
            developer=self.dev,
            key_name="Dev Key",
            secret_key="vish_live_devkey_phase3d_a4",
            public_key="vish_pub_devkey_phase3d_a4",
            environment="production",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Drive 3D",
            job_title="Backend Engineer",
            job_description="Build Django APIs",
            status="active",
        )
        self.draft = ResumeDraft.objects.create(
            seeker=self.seeker,
            title="My Resume",
            template_id="modern",
            content={"personalInfo": {"fullName": "Alice"}, "skills": ["Python"]},
        )
        self.version = ResumeVersion.objects.create(
            draft=self.draft,
            title="v1",
            content=self.draft.content,
        )
        self.webhook = Webhook.objects.create(
            developer=self.dev,
            url="https://example.invalid/webhook",
            events=["resume.parsed"],
            secret="whsec_dummy_test",
            is_active=True,
        )
        self.embed = EmbedToken.objects.create(
            developer=self.dev,
            token="vish_embed_dummy_test",
            allowed_domain="example.com",
            permissions=["view_candidates"],
            is_active=True,
        )
        self.ticket = SupportTicket.objects.create(
            name="Alice",
            email="alice@seeker.example",
            subject="Help",
            message="Need assistance",
            status="open",
        )
        self.review = Review.objects.create(
            seeker=self.seeker,
            company=self.company,
            user_type="job_seeker",
            rating=5,
            text="Great recruiting experience overall!",
        )

        self.admin_token = _make_jwt({"company_id": "admin", "email": "admin@between.indevs.in", "role": "super_admin", "is_admin": True})
        self.rec_token = _make_jwt({"company_id": str(self.company.id), "email": self.company.email, "tier": "free"})
        self.seeker_token = _make_jwt({"seeker_id": str(self.seeker.id), "email": self.seeker.email, "tier": "premium"})
        self.dev_token = _make_jwt({"developer_id": str(self.dev.id), "email": self.dev.email, "tier": "business"})

    def tearDown(self):
        cache.clear()
        self._clear_all()

    def _clear_all(self):
        Review.objects.all().delete()
        SupportTicket.objects.all().delete()
        EmbedToken.objects.all().delete()
        Webhook.objects.all().delete()
        ResumeVersion.objects.all().delete()
        ResumeDraft.objects.all().delete()
        Session.objects.all().delete()
        DeveloperAPIKey.objects.all().delete()
        DeveloperAccount.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()

    @staticmethod
    def _json(resp):
        return json.loads(resp.content.decode("utf-8"))

    def _assert_sanitized_500(self, resp, label):
        body = resp.content.decode("utf-8")
        self.assertEqual(resp.status_code, 500, f"{label}: expected 500, got {resp.status_code} ({body})")
        data = json.loads(body)
        self.assertFalse(data.get("success"), label)
        self.assertEqual(data.get("error"), GENERIC_500, f"{label}: got {data.get('error')!r}")
        self.assertNotIn(SECRET_ERR, body, label)
        self.assertNotIn("traceback", body.lower(), label)

    def _assert_no_leak(self, resp, expected_status, label):
        body = resp.content.decode("utf-8")
        self.assertEqual(resp.status_code, expected_status, f"{label}: expected {expected_status}, got {resp.status_code} ({body})")
        self.assertNotIn(SECRET_ERR, body, label)
        self.assertNotIn("traceback", body.lower(), label)

    def _post(self, path, payload=None, raw=None, token=None, api_key=None, **extra):
        headers = dict(extra)
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        if api_key:
            headers["HTTP_X_API_KEY"] = api_key
        data = raw if raw is not None else json.dumps(payload or {})
        return self.factory.post(path, data=data, content_type="application/json", **headers)

    def _get(self, path, token=None, api_key=None, **extra):
        headers = dict(extra)
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        if api_key:
            headers["HTTP_X_API_KEY"] = api_key
        return self.factory.get(path, **headers)

    def _patch(self, path, payload=None, raw=None, token=None, api_key=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        if api_key:
            headers["HTTP_X_API_KEY"] = api_key
        data = raw if raw is not None else json.dumps(payload or {})
        return self.factory.patch(path, data=data, content_type="application/json", **headers)

    def _delete(self, path, payload=None, token=None, api_key=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        if api_key:
            headers["HTTP_X_API_KEY"] = api_key
        if payload is not None:
            return self.factory.delete(path, data=json.dumps(payload), content_type="application/json", **headers)
        return self.factory.delete(path, **headers)

    # ── 1. Debug endpoint gating ─────────────────────────────────────────────

    def test_01_debug_project_relevance_strictly_gated(self):
        # DEBUG=False -> 404 for everyone (unauth, seeker, admin)
        for label, tok in (("unauth", None), ("seeker", self.seeker_token), ("admin", self.admin_token)):
            with self.subTest(debug=False, caller=label):
                req = self._post("/api/debug/project-relevance", {"resume": {}, "job_description": "py"}, token=tok)
                resp = seeker_resume_builder.debug_project_relevance(req)
                self.assertEqual(resp.status_code, 404)
                self.assertEqual(self._json(resp)["error"], "Not found")

        # DEBUG=True -> requires admin JWT
        with override_settings(DEBUG=True):
            r_unauth = seeker_resume_builder.debug_project_relevance(
                self._post("/api/debug/project-relevance", {"resume": {}})
            )
            self.assertEqual(r_unauth.status_code, 401)

            r_seeker = seeker_resume_builder.debug_project_relevance(
                self._post("/api/debug/project-relevance", {"resume": {}}, token=self.seeker_token)
            )
            self.assertEqual(r_seeker.status_code, 403)

            r_get = seeker_resume_builder.debug_project_relevance(
                self._get("/api/debug/project-relevance", token=self.admin_token)
            )
            self.assertEqual(r_get.status_code, 405)

            r_bad_json = seeker_resume_builder.debug_project_relevance(
                self._post("/api/debug/project-relevance", raw=b"{bad", token=self.admin_token)
            )
            self.assertEqual(r_bad_json.status_code, 400)

            mock_agent = MagicMock()
            mock_agent.analyze.return_value = {"detailed_breakdown": {"project_relevance": {"score": 88.0, "reason": "ok"}}}
            with patch("api.views.seeker_resume_builder.AtsCompatibilityAgent", return_value=mock_agent):
                r_ok = seeker_resume_builder.debug_project_relevance(
                    self._post("/api/debug/project-relevance", {"resume": {"projects": []}, "job_description": "django"}, token=self.admin_token)
                )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(self._json(r_ok)["data"]["final_project_score"], 88.0)

            with patch("api.views.seeker_resume_builder.AtsCompatibilityAgent", side_effect=RuntimeError(SECRET_ERR)):
                r_500 = seeker_resume_builder.debug_project_relevance(
                    self._post("/api/debug/project-relevance", {"resume": {}}, token=self.admin_token)
                )
            self._assert_sanitized_500(r_500, "debug_project_relevance")

    # ── 2. Forced-exception sanitization across ALL 24 modified modules ──────

    def test_02_forced_exceptions_sanitized_across_all_24_modules(self):
        err = RuntimeError(SECRET_ERR)
        logger_names = [
            "api.views.admin_views", "api.views.apikey_auth", "api.views.chat",
            "api.views.companies", "api.views.export", "api.views.github_auth",
            "api.views.google_auth", "api.views.ingest", "api.views.jobs",
            "api.views.parse", "api.views.recruiter_auth", "api.views.recruiter_billing",
            "api.views.reviews", "api.views.seeker_auth", "api.views.seeker_billing",
            "api.views.seeker_resume", "api.views.seeker_resume_builder", "api.views.sessions",
            "api.views.developer.auth", "api.views.developer.billing", "api.views.developer.embed",
            "api.views.developer.keys", "api.views.developer.usage", "api.views.developer.webhooks",
        ]

        cases = [
            # admin_views
            ("admin_views.admin_dashboard", "api.views.admin_views.JobSeekerAccount.objects.all",
             lambda: admin_views.admin_dashboard(self._get("/api/v1/admin/dashboard", token=self.admin_token))),
            ("admin_views.admin_groq_keys", "api.views.admin_views.GroqApiKey.objects.all",
             lambda: admin_views.admin_groq_keys(self._get("/api/v1/admin/groq-keys", token=self.admin_token))),
            # apikey_auth
            ("apikey_auth.token_from_key", "api.views.apikey_auth.APIKey.objects.filter",
             lambda: apikey_auth.token_from_key(self._post("/api/v1/auth/token-from-key", {"api_key": "x"}))),
            # chat
            ("chat.chat", "api.views.chat.RecruiterChatbotAgent",
             lambda: chat.chat(self._post(f"/api/v1/sessions/{self.session.id}/chat", {"message": "hi"}, api_key=self.api_key.secret_key), str(self.session.id))),
            # companies
            ("companies.public_list_companies", "api.views.companies.Company.objects.filter",
             lambda: companies.public_list_companies(self._get("/api/v1/public/companies"))),
            # export
            ("export.export_candidates", "api.views.export.Candidate.objects.filter",
             lambda: export.export_candidates(self._get(f"/api/v1/sessions/{self.session.id}/export/candidates", api_key=self.api_key.secret_key), str(self.session.id))),
            # github_auth
            ("github_auth.recruiter_auth_github", "api.views.github_auth.Company.objects.filter",
             lambda: self._call_github_db_err()),
            # google_auth
            ("google_auth.recruiter_auth_google", "api.views.google_auth.Company.objects.filter",
             lambda: self._call_google_db_err()),
            # ingest
            ("ingest.get_job_status", "api.views.ingest.IngestJob.objects.select_related",
             lambda: ingest.get_job_status(self._get(f"/api/v1/ingest/status/{uuid.uuid4()}", api_key=self.api_key.secret_key), str(uuid.uuid4()))),
            # jobs
            ("jobs.list_public_jobs", "api.views.jobs.Session.objects.filter",
             lambda: jobs.list_public_jobs(self._get("/api/v1/public/jobs"))),
            # parse
            ("parse.global_match", "api.views.parse.Session.objects.filter",
             lambda: parse.global_match(self._post("/api/v1/match", {"job_title": "Eng", "job_description": "Py"}, api_key=self.api_key.secret_key))),
            # recruiter_auth
            ("recruiter_auth.get_api_keys", "api.views.recruiter_auth.APIKey.objects.filter",
             lambda: recruiter_auth.get_api_keys(self._get("/api/v1/auth/api-keys", token=self.rec_token))),
            # recruiter_billing
            ("recruiter_billing.current_subscription", "api.views.recruiter_billing.CompanyBillingSubscription.objects.filter",
             lambda: recruiter_billing.current_subscription(self._get("/api/v1/billing/current", token=self.rec_token))),
            # reviews
            ("reviews.public_company_reviews", "api.views.reviews.Company.objects.filter",
             lambda: reviews.public_company_reviews(self._get(f"/api/v1/public/companies/{self.company.id}/reviews"), str(self.company.id))),
            # seeker_auth
            ("seeker_auth.login", "api.views.seeker_auth.JobSeekerAccount.objects.filter",
             lambda: seeker_auth.login(self._post("/api/v1/seeker/auth/login", {"email": "a@b.com", "password": "secret"}))),
            # seeker_billing
            ("seeker_billing.current_subscription", "api.views.seeker_billing.SeekerBillingSubscription.objects.filter",
             lambda: seeker_billing.current_subscription(self._get("/api/v1/seeker/billing/current", token=self.seeker_token))),
            # seeker_resume
            ("seeker_resume.enhance_resume", "api.views.seeker_resume.ResumeEnhancerAgent",
             lambda: seeker_resume.enhance_resume(self._post("/api/v1/seeker/resume/enhance", {}, token=self.seeker_token))),
            # seeker_resume_builder
            ("seeker_resume_builder.manage_drafts", "api.views.seeker_resume_builder.ResumeDraft.objects.filter",
             lambda: seeker_resume_builder.manage_drafts(self._get("/api/v1/seeker/resume/drafts", token=self.seeker_token))),
            # sessions
            ("sessions.session_root", "api.views.sessions.Session.objects.filter",
             lambda: sessions.session_root(self._get("/api/v1/sessions", api_key=self.api_key.secret_key))),
            # developer/auth
            ("developer.auth.login", "api.views.developer.auth.DeveloperAccount.objects.filter",
             lambda: dev_auth.login(self._post("/api/developer/auth/login", {"email": "d@b.com", "password": "secret"}))),
            # developer/billing
            ("developer.billing.current_subscription", "api.views.developer.billing.BillingSubscription.objects.filter",
             lambda: dev_billing.current_subscription(self._get("/api/developer/billing/current", token=self.dev_token))),
            # developer/embed
            ("developer.embed.tokens_root", "api.views.developer.embed.EmbedToken.objects.filter",
             lambda: dev_embed.tokens_root(self._get("/api/developer/embed/tokens", token=self.dev_token))),
            # developer/keys
            ("developer.keys.keys_root", "api.views.developer.keys.DeveloperAPIKey.objects.filter",
             lambda: dev_keys.keys_root(self._get("/api/developer/keys", token=self.dev_token))),
            # developer/usage
            ("developer.usage.usage_summary", "api.views.developer.usage.MonthlyUsageSummary.objects.filter",
             lambda: dev_usage.usage_summary(self._get("/api/developer/usage/summary", token=self.dev_token))),
            # developer/webhooks
            ("developer.webhooks.webhooks_root", "api.views.developer.webhooks.Webhook.objects.filter",
             lambda: dev_webhooks.webhooks_root(self._get("/api/developer/webhooks", token=self.dev_token))),
        ]

        with _capture_logs(*logger_names) as logs:
            for label, patch_target, fn in cases:
                with self.subTest(endpoint=label):
                    with patch(patch_target, side_effect=err):
                        resp = fn()
                    self._assert_sanitized_500(resp, label)

        log_text = logs.combined_text
        self.assertIn("RuntimeError", log_text)
        self.assertNotIn(SECRET_ERR, log_text)
        self.assertNotIn("Traceback", log_text)

    def _call_github_db_err(self):
        with patch("api.views.github_auth.verify_github_code", return_value={"email": "x@y.com", "name": "X"}):
            return github_auth.recruiter_auth_github(self._post("/api/v1/auth/login-github", {"code": "abc"}))

    def _call_google_db_err(self):
        with patch("api.views.google_auth.verify_google_token", return_value={"email": "x@y.com", "name": "X"}):
            return google_auth.recruiter_auth_google(self._post("/api/v1/auth/login-google", {"credential": "abc"}))

    # ── 3. Unsafe 400 / 401 / webhook error catch-alls sanitized ─────────────

    def test_03_unsafe_4xx_and_gateway_errors_sanitized(self):
        # apikey_auth.verify_token bad JWT
        r1 = apikey_auth.verify_token(self._post("/api/v1/auth/verify", {"token": "not-a-jwt"}))
        self._assert_no_leak(r1, 401, "apikey_auth.verify_token")
        self.assertEqual(self._json(r1)["error"], "Invalid or expired token")

        # recruiter_auth.cross_portal_login bad JWT
        r2 = recruiter_auth.cross_portal_login(
            self._post("/api/v1/auth/cross-login", {"token": "not-a-jwt", "target_role": "seeker"})
        )
        self._assert_no_leak(r2, 401, "recruiter_auth.cross_portal_login")
        self.assertEqual(self._json(r2)["error"], "Invalid or expired token")

        # chat.chat ValueError
        mock_chatbot = MagicMock()
        mock_chatbot.chat.side_effect = ValueError(SECRET_ERR)
        with patch("api.views.chat.RecruiterChatbotAgent", return_value=mock_chatbot):
            r3 = chat.chat(
                self._post(f"/api/v1/sessions/{self.session.id}/chat", {"message": "hi"}, api_key=self.api_key.secret_key),
                str(self.session.id),
            )
        self._assert_no_leak(r3, 400, "chat.chat ValueError")
        self.assertEqual(self._json(r3)["error"], "Invalid chat request.")

        # github_auth unexpected ValueError / verify exception
        with patch("api.views.github_auth.verify_github_code", side_effect=ValueError(SECRET_ERR)):
            r4 = github_auth.recruiter_auth_github(self._post("/api/v1/auth/login-github", {"code": "abc"}))
        self._assert_no_leak(r4, 400, "github_auth ValueError")
        self.assertEqual(self._json(r4)["error"], "GitHub authentication failed")

        # google_auth unexpected ValueError
        with patch("api.views.google_auth.verify_google_token", side_effect=ValueError(SECRET_ERR)):
            r5 = google_auth.recruiter_auth_google(self._post("/api/v1/auth/login-google", {"credential": "abc"}))
        self._assert_no_leak(r5, 400, "google_auth ValueError")
        self.assertEqual(self._json(r5)["error"], "Invalid Google credentials")

        # ingest OAuth config & exchange failures
        with patch("api.views.ingest._get_google_flow", side_effect=RuntimeError(SECRET_ERR)):
            r6 = ingest.get_google_oauth_url(
                self._get(f"/api/v1/ingest/oauth/google/url?type=gmail&session_id={self.session.id}", api_key=self.api_key.secret_key)
            )
        self._assert_no_leak(r6, 400, "ingest.get_google_oauth_url")
        self.assertEqual(self._json(r6)["error"], "Google OAuth configuration error.")

        for fn, path, payload in (
            (ingest.gmail_connect, "/api/v1/ingest/gmail/connect", {"session_id": str(self.session.id), "auth_code": "c"}),
            (ingest.gdrive_connect, "/api/v1/ingest/gdrive/connect", {"session_id": str(self.session.id), "auth_code": "c"}),
            (ingest.google_form, "/api/v1/ingest/google-form", {"session_id": str(self.session.id), "auth_code": "c"}),
        ):
            with patch("api.views.ingest._get_google_flow", side_effect=RuntimeError(SECRET_ERR)):
                ri = fn(self._post(path, payload, api_key=self.api_key.secret_key))
            self._assert_no_leak(ri, 400, path)
            self.assertEqual(self._json(ri)["error"], "Google OAuth token exchange failed.")

        # billing payment gateway errors (recruiter, seeker, developer)
        fake_razorpay = MagicMock()
        fake_razorpay.Client.return_value.order.create.side_effect = RuntimeError(SECRET_ERR)
        with patch.dict(sys.modules, {"razorpay": fake_razorpay}):
            with patch.object(recruiter_billing, "RAZORPAY_KEY_ID", "k"), \
                 patch.object(recruiter_billing, "RAZORPAY_KEY_SECRET", "s"):
                rb = recruiter_billing.subscribe(self._post("/api/v1/billing/subscribe", {"plan": "business"}, token=self.rec_token))
            self._assert_no_leak(rb, 400, "recruiter_billing.subscribe")
            self.assertEqual(self._json(rb)["error"], "Payment gateway error.")

            with patch.object(seeker_billing, "RAZORPAY_KEY_ID", "k"), \
                 patch.object(seeker_billing, "RAZORPAY_KEY_SECRET", "s"):
                sb = seeker_billing.subscribe(self._post("/api/v1/seeker/billing/subscribe", {"plan": "premium"}, token=self.seeker_token))
            self._assert_no_leak(sb, 400, "seeker_billing.subscribe")
            self.assertEqual(self._json(sb)["error"], "Payment gateway error.")

            with patch.object(dev_billing, "RAZORPAY_KEY_ID", "k"), \
                 patch.object(dev_billing, "RAZORPAY_KEY_SECRET", "s"):
                db = dev_billing.subscribe(self._post("/api/developer/billing/subscribe", {"plan": "starter"}, token=self.dev_token))
            self._assert_no_leak(db, 400, "developer.billing.subscribe")
            self.assertEqual(self._json(db)["error"], "Payment gateway error.")

        # developer/webhooks test_webhook delivery failure never leaks raw exception string
        with patch("api.services.ssrf_guard.safe_pinned_https_request", side_effect=RuntimeError(SECRET_ERR)):
            rw = dev_webhooks.test_webhook(
                self._post(f"/api/developer/webhooks/{self.webhook.id}/test", {}, token=self.dev_token),
                str(self.webhook.id),
            )
        self._assert_no_leak(rw, 200, "developer.webhooks.test_webhook")
        self.assertEqual(self._json(rw)["data"]["error"], "Delivery failed (RuntimeError)")

        # SSRF-blocked URL returns sanitized error without leaking details
        rw_ssrf = dev_webhooks.test_webhook(
            self._post(f"/api/developer/webhooks/{self.webhook.id}/test", {}, token=self.dev_token),
            str(self.webhook.id),
        )
        self._assert_no_leak(rw_ssrf, 200, "developer.webhooks.test_webhook.ssrf")
        self.assertEqual(self._json(rw_ssrf)["data"]["error"], "Webhook URL is not permitted.")

    # ── 4. Malformed JSON & malformed UUID return clean 400 ──────────────────

    def test_04_malformed_json_and_uuid_return_400(self):
        bad_bodies = [b"{bad", b"\xff\xfe", b"[]", b"42"]
        json_endpoints = [
            (admin_views.admin_login, "/api/v1/admin/auth/login", None, None),
            (apikey_auth.generate_key_endpoint, "/api/v1/auth/generate-key", self.rec_token, None),
            (recruiter_auth.login, "/api/v1/auth/login", None, None),
            (seeker_auth.login, "/api/v1/seeker/auth/login", None, None),
            (dev_auth.login, "/api/developer/auth/login", None, None),
            (github_auth.recruiter_auth_github, "/api/v1/auth/login-github", None, None),
            (google_auth.recruiter_auth_google, "/api/v1/auth/login-google", None, None),
            (sessions.session_root, "/api/v1/sessions", None, self.api_key.secret_key),
            (dev_webhooks.webhooks_root, "/api/developer/webhooks", self.dev_token, None),
            (dev_embed.tokens_root, "/api/developer/embed/tokens", self.dev_token, None),
            (dev_keys.keys_root, "/api/developer/keys", self.dev_token, None),
            (recruiter_billing.subscribe, "/api/v1/billing/subscribe", self.rec_token, None),
            (seeker_billing.subscribe, "/api/v1/seeker/billing/subscribe", self.seeker_token, None),
            (dev_billing.subscribe, "/api/developer/billing/subscribe", self.dev_token, None),
            (seeker_resume_builder.manage_drafts, "/api/v1/seeker/resume/drafts", self.seeker_token, None),
            (reviews.seeker_reviews_root, "/api/v1/seeker/reviews", self.seeker_token, None),
        ]
        for fn, path, tok, ak in json_endpoints:
            for raw in bad_bodies:
                with self.subTest(endpoint=path, raw=raw):
                    resp = fn(self._post(path, raw=raw, token=tok, api_key=ak))
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(self._json(resp)["error"], "Invalid JSON body")

        # Reconciled stricter policy (hotfix/security-head): generate_key_endpoint requires recruiter JWT
        # and derives the company from request.company (ignores client-supplied user_id).
        r_gk_unauth = apikey_auth.generate_key_endpoint(
            self._post("/api/v1/auth/generate-key", {"user_id": "not-a-uuid"})
        )
        self._assert_no_leak(r_gk_unauth, 401, "apikey_auth.generate_key_endpoint.unauth")

        bad_uuid = "not-a-uuid"
        uuid_calls = [
            ("chat.get_chat_history", lambda: chat.get_chat_history(self._get(f"/api/v1/sessions/{bad_uuid}/chat/history", api_key=self.api_key.secret_key), bad_uuid)),
            ("export.export_candidates", lambda: export.export_candidates(self._get(f"/api/v1/sessions/{bad_uuid}/export/candidates", api_key=self.api_key.secret_key), bad_uuid)),
            ("sessions.session_detail", lambda: sessions.session_detail(self._get(f"/api/v1/sessions/{bad_uuid}", api_key=self.api_key.secret_key), bad_uuid)),
            ("ingest.get_job_status", lambda: ingest.get_job_status(self._get(f"/api/v1/ingest/status/{bad_uuid}", api_key=self.api_key.secret_key), bad_uuid)),
            ("recruiter_auth.mark_notif_read", lambda: recruiter_auth.mark_recruiter_notification_read(self._post(f"/api/v1/auth/notifications/{bad_uuid}/read", {}, token=self.rec_token), bad_uuid)),
            ("admin_views.resolve_support_ticket", lambda: admin_views.resolve_support_ticket(self._post("/api/v1/admin/tickets/resolve", {"id": bad_uuid}, token=self.admin_token))),
            ("admin_views.public_ticket_lookup", lambda: admin_views.public_ticket_lookup(self._get(f"/api/v1/support/lookup?ticket_id={bad_uuid}"))),
            ("reviews.public_company_reviews", lambda: reviews.public_company_reviews(self._get(f"/api/v1/public/companies/{bad_uuid}/reviews"), bad_uuid)),
            ("reviews.seeker_review_detail", lambda: reviews.seeker_review_detail(self._get(f"/api/v1/seeker/reviews/{bad_uuid}", token=self.seeker_token), bad_uuid)),
            ("seeker_resume_builder.draft_detail", lambda: seeker_resume_builder.draft_detail(self._get(f"/api/v1/seeker/resume/drafts/{bad_uuid}", token=self.seeker_token), bad_uuid)),
            ("seeker_resume_builder.restore_version", lambda: seeker_resume_builder.restore_version(self._post(f"/api/v1/seeker/resume/drafts/{bad_uuid}/versions/{bad_uuid}/restore", {}, token=self.seeker_token), bad_uuid, bad_uuid)),
            ("developer.keys.key_operations", lambda: dev_keys.key_operations(self._delete(f"/api/developer/keys/{bad_uuid}", token=self.dev_token), bad_uuid)),
            ("developer.embed.revoke_embed_token", lambda: dev_embed.revoke_embed_token(self._delete(f"/api/developer/embed/tokens/{bad_uuid}", token=self.dev_token), bad_uuid)),
            ("developer.webhooks.webhook_operations", lambda: dev_webhooks.webhook_operations(self._delete(f"/api/developer/webhooks/{bad_uuid}", token=self.dev_token), bad_uuid)),
        ]
        for label, call in uuid_calls:
            with self.subTest(uuid_endpoint=label):
                resp = call()
                self._assert_no_leak(resp, 400, label)

    # ── 5. health_check hides exception text when DEBUG=False ────────────────

    def test_05_health_check_hides_details_when_debug_false(self):
        mock_cursor_cm = MagicMock()
        mock_cursor_cm.__enter__.side_effect = RuntimeError(SECRET_ERR)
        with patch("django.db.connection.cursor", return_value=mock_cursor_cm):
            resp = recruiter_auth.health_check(self._get("/health"))
        body = resp.content.decode("utf-8")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(SECRET_ERR, body)
        self.assertEqual(self._json(resp)["data"]["checks"]["database"]["detail"], "Database connection failed")
        self.assertEqual(self._json(resp)["data"]["checks"]["redis"]["detail"], "Redis connection failed")
