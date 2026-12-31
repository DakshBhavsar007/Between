"""
Phase 3C.9 — URL Validation, Email Escaping, Isolation & Workflow Regression Tests
──────────────────────────────────────────────────────────────────────────────────
Covers all 12 Phase 3C.9 requirements on isolated in-memory SQLite (zero Neon DB,
zero real emails, zero real Zoho HTTP requests):

1.  Password-reset HTML injection (`forgot_password_recruiter`,
    `forgot_password_seeker`, `forgot_password_developer`).
2.  Verification email HTML injection (`_build_otp_html` + `send_email_otp`).
3.  CR/LF email subject injection (`_clean_subject` in `password_reset`,
    `verification`, and `assessment_result_release_service`).
4.  Assessment-result email subject & HTML safety (`_build_approved_result_email`).
5.  Company email failure isolation in `apply_job`.
6.  Candidate status email failure isolation in `candidate_action("hire")` and
    zero raw provider error leakage.
7.  Offer-letter email attempted independently on valid `hire`, suppressed on
    duplicate repeated `hire`.
8.  Future `result_announcement_date` defers `forward`, `reject`, and `hire`
    before any DB mutation, file write, task scheduling, notification, or email.
9.  Offer file filename validation (null-byte, control chars, dot-only, malformed
    path chars) returns HTTP 400 BEFORE mutation; valid PDF upload succeeds and
    never exposes server path in email.
10. Soft-deleted candidate (`deleted_at` set) returns 404 on `candidate_action`,
    is excluded from `bulk_reject`, and is excluded from `total_hired` /
    `total_rejected` in `list_candidates` and `list_candidates_no_session`.
11. Unsafe assessment/auth URL rejection (`_safe_http_url` with
    `require_trusted_origin=True`, `send_status_update_to_seeker`,
    `send_round_unlocked_to_seeker`, `send_password_reset_email`,
    `send_recruiter_team_invite_email`).
12. Existing Phase 3B result release protections remain intact (`409` on
    unreleased, `approve_result_release` does not auto-send, `unknown_delivery`
    blocks blind retry with `409`).
"""

from datetime import timedelta
import json
import os
import socket
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.http.request import QueryDict
from django.test import RequestFactory, override_settings
from django.test.client import encode_multipart
from django.utils import timezone
from django.utils.datastructures import MultiValueDict
import httpx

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
    _build_approved_result_email,
    _clean_subject as release_clean_subject,
    approve_result_release,
    get_release_meta,
    mark_attempt_evaluated,
    send_approved_result_email,
)
from api.services.zeptomail_backend import DEFAULT_ZOHO_CPAAS_API_URL
from api.views import candidates as cand_views
from api.views import password_reset as pw_reset_views
from api.views import verification as verification_views
from api.views.seeker_auth import _make_seeker_token

# Stub only agents.interview_agent during import (matches existing Phase 3C tests).
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod

FAKE_TOKEN = "fake-zoho-secret-token-3c9-000"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"


def _import_celery_worker_preserving_socket():
    orig_getaddrinfo = socket.getaddrinfo
    try:
        import workers.celery_worker as celery_worker
        return celery_worker
    finally:
        socket.getaddrinfo = orig_getaddrinfo


def _make_mock_httpx_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


def _make_allow_redis_mock():
    mock_redis = MagicMock()
    mock_redis.incr.return_value = 1
    mock_redis.expire.return_value = True
    return mock_redis


class Phase3C9SecurityAndWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()
        cls._settings_override = override_settings(
            EMAIL_PROVIDER="zeptomail",
            EMAIL_BACKEND=BACKEND_PATH,
            DEFAULT_FROM_EMAIL="Between AI <support@between.indevs.in>",
            ZOHO_CPAAS_API_URL=DEFAULT_ZOHO_CPAAS_API_URL,
            ZOHO_CPAAS_API_KEY=FAKE_TOKEN,
            ZOHO_CPAAS_TIMEOUT=10.0,
            RESULT_EMAIL_STALE_MINUTES=10,
            CACHES={
                "default": {
                    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                    "LOCATION": "phase3c9-test-cache",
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
        self.company = Company.objects.create(
            name="Acme Hiring Labs",
            email="recruiter@acme.example",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Acme Key 3C9",
            secret_key="sk_test_phase3c9_acme",
            public_key="pk_test_phase3c9_acme",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3C.9 Drive",
            job_title="Platform Security Engineer",
            job_description="Build secure hiring workflows",
            status="active",
            inferred_skills=["Python", "Django", "Security"],
            criteria={"location": "Remote, India"},
            rounds=[
                {"order": 1, "name": "Aptitude Screening", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Coding Challenge", "round_type": "coding", "result_announcement_date": None},
                {"order": 3, "name": "Final Interview", "round_type": "interview", "result_announcement_date": None},
            ],
        )
        self.round_1 = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude Screening", passing_score=60
        )
        self.round_2 = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding Challenge", passing_score=60
        )
        self.round_3 = SessionRound.objects.create(
            session=self.session, round_type="interview", round_number=3, name="Final Interview", passing_score=60
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2+2=?",
            options={"A": "4", "B": "5"},
            correct_option="A",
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

    def _create_seeker(self, email="maya@example.com", name="Maya Rao", skills=None, tier="free"):
        return JobSeekerAccount.objects.create(
            full_name=name,
            email=email,
            password_hash="hash",
            skills=skills if skills is not None else ["Python", "Django", "Security"],
            location="Remote, India",
            resume_data={"total_experience_years": 4, "location": "Remote, India"},
            tier=tier,
        )

    def _create_platform_candidate(
        self,
        email="maya@example.com",
        name="Maya Rao",
        match_score=91.5,
        round_index=1,
        status="new",
        deleted_at=None,
    ):
        seeker = self._create_seeker(email=email, name=name)
        cand = Candidate.objects.create(
            session=self.session,
            seeker=seeker,
            name=name,
            email=email,
            normalized_email=email.strip().lower(),
            pipeline_stage="applied",
            status=status,
            current_round_index=round_index,
            match_score=match_score,
            deleted_at=deleted_at,
        )
        app = JobApplication.objects.create(
            seeker=seeker,
            session=self.session,
            candidate=cand,
            status="applied",
        )
        return cand, seeker, app

    def _patch_action(self, session_id, candidate_id, payload):
        return self.factory.patch(
            f"/api/v1/sessions/{session_id}/candidates/{candidate_id}/action",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_API_KEY=self.api_key.secret_key,
        )

    def _assert_no_double_escaping(self, html_body: str):
        for doubled in ("&amp;lt;", "&amp;gt;", "&amp;amp;", "&amp;quot;", "&amp;#x27;"):
            self.assertNotIn(doubled, html_body, f"Double-escaped entity {doubled!r} found in HTML")

    def _create_submitted_mcq_attempt(self, cand):
        return ApplicantRoundAttempt.objects.create(
            candidate=cand,
            round=self.round_1,
            access_token=f"tok-mcq-{uuid.uuid4().hex}",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="submitted",
            submitted_at=timezone.now(),
            mcq_questions_served=[str(self.q1.id)],
            mcq_answers={str(self.q1.id): "A"},
            mcq_score=100.0,
            autosaved_payload={"_mcq_correct_count": 1},
        )

    # ── 1. Password-reset HTML injection (all 3 portals) ─────────────────────

    def test_01_password_reset_html_injection_all_portals(self):
        raw_name = '<script>alert(1)</script> " onmouseover="alert(1)" O\'Brien & Co'
        escaped_name = (
            "&lt;script&gt;alert(1)&lt;/script&gt; &quot; onmouseover=&quot;alert(1)&quot; "
            "O&#x27;Brien &amp; Co"
        )
        comp = Company.objects.create(
            name=raw_name,
            email="pw_recruiter@example.com",
            password_hash="hash",
        )
        seeker = self._create_seeker(email="pw_seeker@example.com", name=raw_name)
        from api.models import DeveloperAccount
        dev = DeveloperAccount.objects.create(
            company_name=raw_name,
            full_name=raw_name,
            email="pw_dev@example.com",
            password_hash="hash",
        )

        cases = [
            ("recruiter", pw_reset_views.forgot_password_recruiter, comp.email, "Recruiter Account:", "/reset-password?token="),
            ("seeker", pw_reset_views.forgot_password_seeker, seeker.email, "Seeker Account:", "/seeker/reset-password?token="),
            ("developer", pw_reset_views.forgot_password_developer, dev.email, "Developer Account:", "/developer/reset-password?token="),
        ]

        mock_redis = _make_allow_redis_mock()
        for portal, view_fn, target_email, subtitle_prefix, link_fragment in cases:
            with self.subTest(portal=portal):
                req = self.factory.post(
                    f"/api/v1/{portal}/forgot-password",
                    data=json.dumps({"email": target_email}),
                    content_type="application/json",
                )
                with patch("api.decorators.redis_client", mock_redis), patch(
                    "api.views.password_reset.send_email", return_value=True
                ) as mock_send:
                    resp = view_fn(req)

                self.assertEqual(resp.status_code, 200)
                mock_send.assert_called_once()
                kw = mock_send.call_args.kwargs
                html_body = kw["html_body"]
                text_body = kw["text_body"]
                subject = kw["subject"]

                # Subject has no CR/LF
                self.assertNotIn("\r", subject)
                self.assertNotIn("\n", subject)

                # Both subtitle and body_content_html contain escaped payload
                self.assertIn(f"{subtitle_prefix} {escaped_name}", html_body)
                self.assertIn(f"<p>Hi <strong>{escaped_name}</strong>,</p>", html_body)

                # Raw payload never appears in HTML; zero double-escaping; markup intact
                self.assertNotIn("<script>", html_body.lower())
                self.assertNotIn('" onmouseover="', html_body.lower())
                self._assert_no_double_escaping(html_body)

                # Plain-text body stays unescaped and free of HTML markup
                self.assertIn(f"Hi {raw_name},", text_body)
                self.assertNotIn("<strong>", text_body.lower())
                self.assertNotIn("<p>", text_body.lower())

                # Reset link preserved cleanly in both HTML and text body
                self.assertIn(link_fragment, html_body)
                self.assertIn(f"&type={portal}", html_body)
                self.assertIn(link_fragment, text_body)
                self.assertIn(f"&type={portal}", text_body)

    # ── 2. Verification email HTML injection ─────────────────────────────────

    def test_02_verification_email_html_injection(self):
        raw_purpose = '<script>alert(1)</script> " onmouseover="x()" O\'Brien & Co'
        escaped_purpose = (
            "&lt;script&gt;alert(1)&lt;/script&gt; &quot; onmouseover=&quot;x()&quot; "
            "O&#x27;Brien &amp; Co"
        )
        raw_otp = '<script>"12&34\'</script>'
        escaped_otp = "&lt;script&gt;&quot;12&amp;34&#x27;&lt;/script&gt;"

        rendered = verification_views._build_otp_html(raw_otp, purpose=raw_purpose)
        self.assertIn(f"Use this 6-digit code for {escaped_purpose}", rendered)
        self.assertIn(f"<strong>{escaped_purpose}</strong>", rendered)
        self.assertIn(escaped_otp, rendered)
        self.assertNotIn("<script>", rendered.lower())
        self.assertNotIn('" onmouseover="', rendered.lower())
        self._assert_no_double_escaping(rendered)
        self.assertIn("<p>", rendered)
        self.assertIn("<strong>5 minutes</strong>", rendered)

        # Also exercise send_email_otp view end-to-end (shared Redis store + clean subject + escaped body)
        mock_redis = _make_allow_redis_mock()
        redis_store = {}
        mock_redis.setex.side_effect = lambda k, _ttl, v: redis_store.__setitem__(k, v)
        mock_redis.get.side_effect = lambda k: redis_store.get(k)
        mock_redis.delete.side_effect = lambda k: redis_store.pop(k, None)
        req = self.factory.post(
            "/api/v1/verify/send-email-otp",
            data=json.dumps({"email": "verify_user@example.com", "role": "seeker", "is_signup": True}),
            content_type="application/json",
        )
        with patch("api.decorators.redis_client", mock_redis), patch(
            "api.views.verification.send_email", return_value=True
        ) as mock_send:
            resp = verification_views.send_email_otp(req)

        self.assertEqual(resp.status_code, 200)
        mock_send.assert_called_once()
        kw = mock_send.call_args.kwargs
        self.assertNotIn("\r", kw["subject"])
        self.assertNotIn("\n", kw["subject"])
        self.assertIn("email verification", kw["html_body"])
        self._assert_no_double_escaping(kw["html_body"])
        self.assertIsNotNone(redis_store.get("otp:seeker:verify_user@example.com"))

    # ── 3. CR/LF email subject injection ─────────────────────────────────────

    def test_03_crlf_email_subject_injection(self):
        clean_fns = {
            "password_reset": pw_reset_views._clean_subject,
            "verification": verification_views._clean_subject,
            "assessment_result_release_service": release_clean_subject,
            "email_service": email_service._clean_subject,
        }
        payloads = [
            "Reset\r\nBcc: evil@example.com",
            "Verify\rX-Injected: 1\nSubject: Hijacked",
            "  Multi   line\n\r\tTitle  ",
        ]
        for mod_name, fn in clean_fns.items():
            for raw in payloads:
                with self.subTest(module=mod_name, raw=raw):
                    cleaned = fn(raw)
                    self.assertNotIn("\r", cleaned)
                    self.assertNotIn("\n", cleaned)
                    self.assertEqual(cleaned, " ".join(cleaned.split()))

    # ── 4. Assessment-result email subject & HTML safety ─────────────────────

    def test_04_assessment_result_email_subject_and_html_safety(self):
        self.company.name = "O'Brien & Co\r\nBcc: evil@example.com <script>alert(1)</script>"
        self.company.save(update_fields=["name"])
        self.session.job_title = 'SecEng\r\nX-Evil: 1 " onmouseover="alert(1)"'
        self.session.save(update_fields=["job_title"])
        self.round_1.name = "Round 1\n<script>bad()</script> & \"Quote\""
        self.round_1.save(update_fields=["name"])

        cand, _, _ = self._create_platform_candidate(
            email="res_safe@example.com",
            name="<script>name()</script> O'Brien & Co",
        )
        attempt = self._create_submitted_mcq_attempt(cand)
        mark_attempt_evaluated(str(attempt.id), "rev@between.indevs.in", "reviewer", "Clean")
        released, _ = approve_result_release(
            str(attempt.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            approved_feedback='Great work on O\'Brien & Co\'s task <img src=x onerror=alert(1)>',
            include_score=False,
            reason="Verified",
            idempotency_key="res-safe-3c9",
        )

        subject, html_body, text_body = _build_approved_result_email(released, get_release_meta(released))
        self.assertNotIn("\r", subject)
        self.assertNotIn("\n", subject)
        self.assertNotIn("<script>", html_body.lower())
        self.assertNotIn("<img ", html_body.lower())
        self.assertNotIn('" onmouseover="', html_body.lower())
        self.assertIn("O&#x27;Brien &amp; Co", html_body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
        self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", html_body)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_body)
        self._assert_no_double_escaping(html_body)
        self.assertIn("O'Brien & Co", text_body)
        self.assertNotIn("<strong>", text_body.lower())

    # ── 5. Company email failure isolation in apply_job ──────────────────────

    def test_05_apply_job_company_email_failure_isolation(self):
        # Case A: company received email fails -> high-match alert AND seeker confirmation still run
        seeker_a = self._create_seeker(email="iso_a@example.com", name="Iso A")
        req_a = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({"cover_note": "Testing isolation A"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {_make_seeker_token(seeker_a)}",
        )
        with patch(
            "api.views.seeker_jobs.send_application_received_to_company",
            side_effect=RuntimeError("RAW_PROVIDER_ERR_COMP_SECRET"),
        ) as mock_comp, patch(
            "api.views.seeker_jobs.send_high_match_alert_to_recruiter",
            return_value=True,
        ) as mock_r2, patch(
            "api.views.seeker_jobs.send_application_confirmation_to_seeker",
            return_value=True,
        ) as mock_seeker, self.assertLogs("api.views.seeker_jobs", level="WARNING") as logs_a:
            resp_a = seeker_jobs.apply_job(req_a, str(self.session.id))

        self.assertEqual(resp_a.status_code, 201)
        mock_comp.assert_called_once()
        mock_r2.assert_called_once()
        mock_seeker.assert_called_once()
        self.assertTrue(JobApplication.objects.filter(seeker=seeker_a, session=self.session).exists())
        self.assertNotIn("RAW_PROVIDER_ERR_COMP_SECRET", resp_a.content.decode("utf-8"))
        self.assertNotIn("RAW_PROVIDER_ERR_COMP_SECRET", "\n".join(logs_a.output))

        # Case B: high-match alert fails -> seeker confirmation still runs
        seeker_b = self._create_seeker(email="iso_b@example.com", name="Iso B")
        req_b = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({"cover_note": "Testing isolation B"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {_make_seeker_token(seeker_b)}",
        )
        with patch(
            "api.views.seeker_jobs.send_application_received_to_company",
            return_value=True,
        ) as mock_comp_b, patch(
            "api.views.seeker_jobs.send_high_match_alert_to_recruiter",
            side_effect=RuntimeError("RAW_PROVIDER_ERR_R2_SECRET"),
        ) as mock_r2_b, patch(
            "api.views.seeker_jobs.send_application_confirmation_to_seeker",
            return_value=True,
        ) as mock_seeker_b, self.assertLogs("api.views.seeker_jobs", level="WARNING") as logs_b:
            resp_b = seeker_jobs.apply_job(req_b, str(self.session.id))

        self.assertEqual(resp_b.status_code, 201)
        mock_comp_b.assert_called_once()
        mock_r2_b.assert_called_once()
        mock_seeker_b.assert_called_once()
        self.assertTrue(JobApplication.objects.filter(seeker=seeker_b, session=self.session).exists())
        self.assertNotIn("RAW_PROVIDER_ERR_R2_SECRET", resp_b.content.decode("utf-8"))
        self.assertNotIn("RAW_PROVIDER_ERR_R2_SECRET", "\n".join(logs_b.output))

    # ── 6. Candidate status email failure isolation & no raw error leak ──────

    def test_06_candidate_action_hire_email_failure_isolation_and_no_leak(self):
        raw_err = "BREVO_SECRET_TOKEN_XYZ provider returned 503 upstream failure"
        cand, _, app = self._create_platform_candidate(email="hire_iso@example.com", round_index=3)

        with patch(
            "api.views.candidates.send_status_update_to_seeker",
            side_effect=RuntimeError(raw_err),
        ) as mock_status, patch(
            "api.views.candidates.send_offer_letter_email",
            return_value=True,
        ) as mock_offer, self.assertLogs("api.views.candidates", level="WARNING") as logs:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "hire"}),
                str(self.session.id),
                str(cand.id),
            )

        self.assertEqual(resp.status_code, 200)
        mock_status.assert_called_once()
        mock_offer.assert_called_once()

        cand.refresh_from_db()
        app.refresh_from_db()
        self.session.refresh_from_db()
        self.assertEqual(cand.status, "hired")
        self.assertEqual(app.status, "hired")
        # Phase 3L fix: hiring one candidate must NOT close the entire job session.
        self.assertEqual(self.session.status, "active")

        resp_text = resp.content.decode("utf-8")
        log_text = "\n".join(logs.output)
        self.assertNotIn("BREVO_SECRET_TOKEN_XYZ", resp_text)
        self.assertNotIn("provider returned 503", resp_text)
        self.assertNotIn("BREVO_SECRET_TOKEN_XYZ", log_text)
        self.assertNotIn("provider returned 503", log_text)

    # ── 7. Offer-letter email sent on valid hire, suppressed on duplicate ────

    def test_07_offer_letter_email_sent_once_and_suppressed_on_duplicate_hire(self):
        cand, seeker, app = self._create_platform_candidate(email="offer_dup@example.com", round_index=3)
        with patch("api.views.candidates.send_status_update_to_seeker", return_value=True) as mock_status, patch(
            "api.views.candidates.send_offer_letter_email", return_value=True
        ) as mock_offer:
            r1 = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "hire"}),
                str(self.session.id),
                str(cand.id),
            )
            r2 = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "hire"}),
                str(self.session.id),
                str(cand.id),
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(mock_status.call_count, 1)
        self.assertEqual(mock_offer.call_count, 1)
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 1)
        app.refresh_from_db()
        self.assertEqual(app.status, "hired")

    # ── 8. Future result_announcement_date defers forward/reject/hire ────────

    def test_08_future_result_announcement_date_defers_all_actions(self):
        future_iso = (timezone.now() + timedelta(days=7)).isoformat()
        celery_worker = _import_celery_worker_preserving_socket()

        for action, start_round in (("forward", 1), ("reject", 1), ("hire", 3)):
            with self.subTest(action=action):
                sess = Session.objects.create(
                    company=self.company,
                    name=f"Deferred {action}",
                    job_title="Security Engineer",
                    job_description="Desc",
                    status="active",
                    rounds=[
                        {"order": 1, "name": "R1", "round_type": "mcq", "result_announcement_date": future_iso if start_round == 1 else None},
                        {"order": 2, "name": "R2", "round_type": "coding", "result_announcement_date": None},
                        {"order": 3, "name": "R3", "round_type": "interview", "result_announcement_date": future_iso if start_round == 3 else None},
                    ],
                )
                seeker = self._create_seeker(email=f"defer_{action}@example.com", name=f"Defer {action}")
                cand = Candidate.objects.create(
                    session=sess,
                    seeker=seeker,
                    name=seeker.full_name,
                    email=seeker.email,
                    normalized_email=seeker.email,
                    pipeline_stage="applied",
                    status="new",
                    current_round_index=start_round,
                )
                app = JobApplication.objects.create(
                    seeker=seeker,
                    session=sess,
                    candidate=cand,
                    status="applied",
                )

                with tempfile.TemporaryDirectory() as tmp_dir:
                    with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
                        if action == "hire":
                            upload = SimpleUploadedFile(
                                "deferred_offer.pdf",
                                b"%PDF-1.4 deferred offer",
                                content_type="application/pdf",
                            )
                            body = encode_multipart("BoUnDaRyDefer", {"action": "hire", "offer_letter": upload})
                            req = self.factory.patch(
                                f"/api/v1/sessions/{sess.id}/candidates/{cand.id}/action",
                                data=body,
                                content_type="multipart/form-data; boundary=BoUnDaRyDefer",
                                HTTP_X_API_KEY=self.api_key.secret_key,
                            )
                        else:
                            req = self._patch_action(sess.id, cand.id, {"action": action})

                        with patch.object(
                            celery_worker.release_round_results, "apply_async", create=True
                        ) as mock_async, patch(
                            "api.views.candidates.send_status_update_to_seeker"
                        ) as mock_status, patch(
                            "api.views.candidates.send_offer_letter_email"
                        ) as mock_offer:
                            resp = cand_views.candidate_action(req, str(sess.id), str(cand.id))

                    self.assertEqual(resp.status_code, 200)
                    payload = json.loads(resp.content)["data"]
                    self.assertTrue(payload.get("deferred"))
                    self.assertEqual(payload.get("code"), "result_announcement_pending")
                    self.assertEqual(payload.get("status"), "new")
                    self.assertEqual(payload.get("current_round_index"), start_round)

                    cand.refresh_from_db()
                    app.refresh_from_db()
                    sess.refresh_from_db()
                    self.assertEqual(cand.status, "new")
                    self.assertEqual(cand.current_round_index, start_round)
                    self.assertEqual(sess.status, "active")
                    self.assertEqual(app.status, "applied")
                    self.assertFalse(app.offer_letter_path)
                    self.assertFalse(os.path.exists(os.path.join(tmp_dir, "offer_letters")))
                    mock_async.assert_not_called()
                    mock_status.assert_not_called()
                    mock_offer.assert_not_called()
                    self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 0)

    # ── 9. Offer file filename validation before mutation + safe valid upload

    def test_09_offer_file_validation_before_mutation_and_safe_valid_upload(self):
        cand, seeker, app = self._create_platform_candidate(email="offer_val@example.com", round_index=3)
        bad_names = [
            "offer\x00.pdf",
            "offer\n.pdf",
            "offer\r.pdf",
            ".",
            "..",
            ".pdf",
            "bad<offer>.pdf",
            "bad:offer.pdf",
            "bad|offer.pdf",
            "bad*offer.pdf",
            "bad?offer.pdf",
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
                for bad_name in bad_names:
                    with self.subTest(bad_name=bad_name):
                        req = self.factory.patch(
                            f"/api/v1/sessions/{self.session.id}/candidates/{cand.id}/action",
                            data=b"placeholder",
                            content_type="multipart/form-data; boundary=BoUnDaRyMock",
                            HTTP_X_API_KEY=self.api_key.secret_key,
                        )
                        fake_upload = SimpleUploadedFile("placeholder.pdf", b"%PDF-1.4 x", content_type="application/pdf")
                        fake_upload._name = bad_name

                        def _inject_files(r=req, u=fake_upload):
                            r._post = QueryDict("action=hire")
                            r._files = MultiValueDict({"offer_letter": [u]})

                        with patch.object(req, "_load_post_and_files", side_effect=_inject_files), patch(
                            "api.views.candidates.send_status_update_to_seeker"
                        ) as mock_status, patch(
                            "api.views.candidates.send_offer_letter_email"
                        ) as mock_offer:
                            resp = cand_views.candidate_action(req, str(self.session.id), str(cand.id))

                        self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad_name!r}, got {resp.status_code}")
                        cand.refresh_from_db()
                        app.refresh_from_db()
                        self.session.refresh_from_db()
                        self.assertEqual(cand.status, "new")
                        self.assertEqual(self.session.status, "active")
                        self.assertEqual(app.status, "applied")
                        self.assertFalse(app.offer_letter_path)
                        self.assertFalse(os.path.exists(os.path.join(tmp_dir, "offer_letters")))
                        mock_status.assert_not_called()
                        mock_offer.assert_not_called()
                        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 0)

                # Valid PDF succeeds and never exposes path in email
                valid_upload = SimpleUploadedFile(
                    "final_offer.pdf",
                    b"%PDF-1.4 valid offer letter",
                    content_type="application/pdf",
                )
                body = encode_multipart("BoUnDaRyValid", {"action": "hire", "offer_letter": valid_upload})
                valid_req = self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{cand.id}/action",
                    data=body,
                    content_type="multipart/form-data; boundary=BoUnDaRyValid",
                    HTTP_X_API_KEY=self.api_key.secret_key,
                )
                with patch("api.services.email_service.send_email", return_value=True) as mock_send:
                    resp_ok = cand_views.candidate_action(valid_req, str(self.session.id), str(cand.id))

            self.assertEqual(resp_ok.status_code, 200)
            app.refresh_from_db()
            offer_dir = os.path.abspath(os.path.join(tmp_dir, "offer_letters"))
            saved_abs = os.path.abspath(app.offer_letter_path)
            self.assertEqual(os.path.commonpath([offer_dir, saved_abs]), offer_dir)
            self.assertTrue(os.path.basename(saved_abs).endswith("_final_offer.pdf"))
            self.assertEqual(mock_send.call_count, 2)
            for call in mock_send.call_args_list:
                blob = f"{call.kwargs['subject']}\n{call.kwargs['html_body']}\n{call.kwargs['text_body']}"
                self.assertNotIn(app.offer_letter_path, blob)
                self.assertNotIn("offer_letters", blob)
                self.assertNotIn("final_offer.pdf", blob)
                self.assertNotIn(tmp_dir, blob)

    # ── 10. Soft-deleted candidate exclusion across endpoints ────────────────

    def test_10_deleted_candidate_excluded_from_action_bulk_reject_and_totals(self):
        now = timezone.now()
        active_new, _, _ = self._create_platform_candidate(email="act_new@example.com", status="new")
        self._create_platform_candidate(email="act_hired@example.com", status="hired")
        self._create_platform_candidate(email="act_rej@example.com", status="rejected")
        del_new, _, _ = self._create_platform_candidate(email="del_new@example.com", status="new", deleted_at=now)
        self._create_platform_candidate(email="del_hired@example.com", status="hired", deleted_at=now)
        self._create_platform_candidate(email="del_rej@example.com", status="rejected", deleted_at=now)

        # candidate_action on soft-deleted candidate returns 404
        r_del_act = cand_views.candidate_action(
            self._patch_action(self.session.id, del_new.id, {"action": "reject"}),
            str(self.session.id),
            str(del_new.id),
        )
        self.assertEqual(r_del_act.status_code, 404)

        # bulk_reject excludes soft-deleted candidate
        r_bulk = cand_views.bulk_reject(
            self.factory.delete(
                f"/api/v1/sessions/{self.session.id}/candidates/bulk-reject",
                data=json.dumps({"candidate_ids": [str(active_new.id), str(del_new.id)]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_bulk.status_code, 200)
        self.assertEqual(json.loads(r_bulk.content)["data"]["rejected_count"], 1)
        active_new.refresh_from_db()
        del_new.refresh_from_db()
        self.assertEqual(active_new.status, "rejected")
        self.assertEqual(del_new.status, "new")

        # list_candidates totals exclude soft-deleted candidates
        r_list = cand_views.list_candidates(
            self.factory.get(
                f"/api/v1/sessions/{self.session.id}/candidates",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_list.status_code, 200)
        list_data = json.loads(r_list.content)["data"]
        self.assertEqual(list_data["total"], 3)
        self.assertEqual(list_data["total_hired"], 1)
        self.assertEqual(list_data["total_rejected"], 2)

        # list_candidates_no_session totals also exclude soft-deleted candidates
        r_all = cand_views.list_candidates_no_session(
            self.factory.get(
                "/api/v1/candidates",
                HTTP_X_API_KEY=self.api_key.secret_key,
            )
        )
        self.assertEqual(r_all.status_code, 200)
        all_data = json.loads(r_all.content)["data"]
        self.assertEqual(all_data["total"], 3)
        self.assertEqual(all_data["total_hired"], 1)
        self.assertEqual(all_data["total_rejected"], 2)

    # ── 11. Unsafe assessment & auth URL rejection ───────────────────────────

    def test_11_unsafe_assessment_and_auth_url_rejection(self):
        rejected_urls = [
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.example/test",
            "/\\evil.example/test",
            "https://evil.example/test",
            "https://between.indevs.in@evil.example/test",
            "https://user:pass@between.indevs.in/test",
            "https://@between.indevs.in/test",
            "https://between.indevs.in.evil.example/test",
            "http://between.indevs.in/test",
            "https://between.indevs.in\ntest",
            "https://between.indevs.in\r\ntest",
            "https://between.indevs.in\x00test",
            "https://between.indevs.in\\evil.example",
            "https://[invalid",
            "https:///nohost",
            "   ",
            "",
        ]
        for bad in rejected_urls:
            with self.subTest(bad_url=bad):
                self.assertEqual(
                    email_service._safe_http_url(bad, fallback="FALLBACK", require_trusted_origin=True),
                    "FALLBACK",
                )

        accepted_urls = {
            "https://between.indevs.in/test/entry?session=1&round=2": "https://between.indevs.in/test/entry?session=1&round=2",
            "http://localhost:5173/test/entry?round=2": "http://localhost:5173/test/entry?round=2",
            "http://localhost:3000/dashboard": "http://localhost:3000/dashboard",
            "/test/entry?round=2": f"{email_service.FRONTEND_URL.rstrip('/')}/test/entry?round=2",
        }
        for good, expected in accepted_urls.items():
            with self.subTest(good_url=good):
                self.assertEqual(
                    email_service._safe_http_url(good, fallback="FALLBACK", require_trusted_origin=True),
                    expected,
                )

        # External safe https:// URLs still allowed when require_trusted_origin=False (e.g. onboarding_link)
        ext_onboarding = "https://careers.employer.example/onboarding/abc"
        self.assertEqual(
            email_service._safe_http_url(ext_onboarding, fallback="", require_trusted_origin=False),
            ext_onboarding,
        )

        # Caller checks: send_status_update_to_seeker, send_round_unlocked_to_seeker,
        # send_password_reset_email, send_recruiter_team_invite_email
        untrusted_samples = (
            "javascript:alert(1)",
            "data:text/html,<script>1</script>",
            "vbscript:msgbox(1)",
            "//evil.example/phish",
            "https://evil.example/test",
            "https://between.indevs.in@evil.example/test",
            "https://between.indevs.in/test\nX-Evil: 1",
        )
        for bad in untrusted_samples:
            with self.subTest(caller_bad_url=bad):
                with patch("api.services.email_service.send_email", return_value=True) as ms:
                    email_service.send_status_update_to_seeker(
                        seeker_email="u@example.com",
                        seeker_name="User",
                        job_title="Role",
                        company_name="Acme",
                        new_status="shortlisted",
                        test_link=bad,
                    )
                self.assertIn("/jobs/applications", ms.call_args.kwargs["html_body"])
                self.assertNotIn("evil.example", ms.call_args.kwargs["html_body"])
                self.assertNotIn("javascript:", ms.call_args.kwargs["html_body"].lower())

                with patch("api.services.email_service.send_email", return_value=True) as mr:
                    email_service.send_round_unlocked_to_seeker(
                        seeker_email="u@example.com",
                        seeker_name="User",
                        job_title="Role",
                        company_name="Acme",
                        round_name="Coding",
                        round_type="coding",
                        test_link=bad,
                    )
                self.assertIn("/jobs/applications", mr.call_args.kwargs["html_body"])
                self.assertNotIn("evil.example", mr.call_args.kwargs["html_body"])

                with patch("api.services.email_service.send_email", return_value=True) as mp:
                    email_service.send_password_reset_email(
                        to_email="u@example.com",
                        user_name="User",
                        reset_url=bad,
                    )
                self.assertIn("/reset-password", mp.call_args.kwargs["html_body"])
                self.assertNotIn("evil.example", mp.call_args.kwargs["html_body"])

                with patch("api.services.email_service.send_email", return_value=True) as mi:
                    email_service.send_recruiter_team_invite_email(
                        to_email="u@example.com",
                        inviter_name="Admin",
                        company_name="Acme",
                        invite_url=bad,
                    )
                self.assertIn("/register?role=recruiter", mi.call_args.kwargs["html_body"])
                self.assertNotIn("evil.example", mi.call_args.kwargs["html_body"])

        # Trusted URLs accepted across all 4 callers
        with patch("api.services.email_service.send_email", return_value=True) as ms:
            email_service.send_status_update_to_seeker(
                seeker_email="u@example.com",
                seeker_name="User",
                job_title="Role",
                company_name="Acme",
                new_status="shortlisted",
                test_link="https://between.indevs.in/test/entry?a=1&b=2",
            )
        self.assertIn("https://between.indevs.in/test/entry?a=1&amp;b=2", ms.call_args.kwargs["html_body"])

        with patch("api.services.email_service.send_email", return_value=True) as mr:
            email_service.send_round_unlocked_to_seeker(
                seeker_email="u@example.com",
                seeker_name="User",
                job_title="Role",
                company_name="Acme",
                round_name="Coding",
                round_type="coding",
                test_link="/test/entry?round=2",
            )
        self.assertIn("/test/entry?round=2", mr.call_args.kwargs["html_body"])

        with patch("api.services.email_service.send_email", return_value=True) as mp:
            email_service.send_password_reset_email(
                to_email="u@example.com",
                user_name="User",
                reset_url="http://localhost:5173/reset-password?token=tok123",
            )
        self.assertIn("http://localhost:5173/reset-password?token=tok123", mp.call_args.kwargs["html_body"])

        with patch("api.services.email_service.send_email", return_value=True) as mi:
            email_service.send_recruiter_team_invite_email(
                to_email="u@example.com",
                inviter_name="Admin",
                company_name="Acme",
                invite_url="https://between.indevs.in/register?invite=inv123",
            )
        self.assertIn("https://between.indevs.in/register?invite=inv123", mi.call_args.kwargs["html_body"])

    # ── 12. Phase 3B result release protections remain intact ────────────────

    def test_12_phase3b_result_release_protections_intact(self):
        cand, _, _ = self._create_platform_candidate(email="p3b@example.com")
        attempt = self._create_submitted_mcq_attempt(cand)

        # Unreleased (submitted) blocked 409
        with patch.object(assessment_result_release_service, "send_email_with_metadata") as mock_send:
            with self.assertRaises(ResultReleaseError) as ctx_sub:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="p3b-sub",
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
                    idempotency_key="p3b-eval",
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
                idempotency_key="p3b-approve",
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
                idempotency_key="p3b-timeout-1",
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
                    idempotency_key="p3b-timeout-2",
                )
        self.assertEqual(ctx_unk.exception.status_code, 409)
        self.assertEqual(ctx_unk.exception.code, "email_delivery_unknown")
        self.assertEqual(retry_client.post.call_count, 0)
