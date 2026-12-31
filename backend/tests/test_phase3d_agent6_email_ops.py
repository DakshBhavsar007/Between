"""
Phase 3D — Agent 6: Email, Provider Reliability & Operational Readiness Tests
──────────────────────────────────────────────────────────────────────────────
Runs strictly against isolated SQLite `:memory:` with mocked HTTP (`httpx.Client`)
— ZERO Neon DB calls, ZERO real emails, ZERO external Zoho calls.

Covers:
1. `zeptomail_backend.py`: no invented idempotency header, sanitized
   `provider_request_id`, `ConnectTimeout`/`PoolTimeout`/`4xx`/`5xx` -> `failed`,
   `ReadTimeout`/`WriteTimeout`/`TimeoutException` -> `unknown`, zero leakage of
   API key / auth header / email local-part / OTP / query tokens.
2. `email_service.py`: `send_email_with_metadata` logs `type(exc).__name__` only
   (no raw exception string), redacts both Zoho and Brevo keys in returned error,
   SMS exception logs class name only; misconfigured `FRONTEND_URL` fails safely
   in `_get_trusted_origins()` and `_safe_http_url()`; `build_between_email_html`
   & `_validate_rendered_cta_url` reject unsafe schemes without regressions.
3. `proctoring_retention.py` & `cleanup_expired_proctoring_data`: dry-run, real
   purge/anonymize, repeat idempotency, preserving unexpired records AND
   preserving assessment answers, scores, `Candidate`, and `ApplicantRoundAttempt`.
4. Phase 3B regression checks: `unknown_delivery`, stale `sending`, slow-worker
   guard, and audit/email log non-exposure of sensitive data.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
import json
import unittest
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMessage
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
import httpx

from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    MCQQuestion,
    ProctoringConsent,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services import email_service
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    compute_queue_bucket,
    compute_release_state,
    get_release_meta,
    is_email_sending_stale,
    mark_attempt_evaluated,
    reconcile_email_delivery,
    send_approved_result_email,
)
from api.services.proctoring_retention import purge_expired_proctoring_location_data
from api.services.zeptomail_backend import (
    DEFAULT_ZOHO_CPAAS_API_URL,
    ZohoCPaaSEmailBackend,
    ZohoCPaaSError,
    sanitize_error_text,
)

FAKE_ZOHO_KEY = "fake-zoho-key-agent6-do-not-use-001"
FAKE_BREVO_KEY = "fake-brevo-key-agent6-do-not-use-002"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"


def _make_mock_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


def _make_response(status_code=200, json_body=None, json_raises=False):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    if json_raises:
        resp.json.side_effect = ValueError("No JSON")
    else:
        resp.json.return_value = json_body if json_body is not None else {}
    return resp


class Phase3DAgent6EmailOpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls._settings_override = override_settings(
            EMAIL_PROVIDER="zeptomail",
            EMAIL_BACKEND=BACKEND_PATH,
            DEFAULT_FROM_EMAIL="Between AI <support@between.indevs.in>",
            ZOHO_CPAAS_API_URL=DEFAULT_ZOHO_CPAAS_API_URL,
            ZOHO_CPAAS_API_KEY=FAKE_ZOHO_KEY,
            ZOHO_CPAAS_TIMEOUT=10.0,
            ANYMAIL={"BREVO_API_KEY": FAKE_BREVO_KEY},
            RESULT_EMAIL_STALE_MINUTES=10,
        )
        cls._settings_override.enable()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_settings_override"):
            cls._settings_override.disable()
        super().tearDownClass()

    def setUp(self):
        self._clear_all()
        self.now = timezone.now()
        self.company = Company.objects.create(
            name="Between AI",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3D Drive",
            job_title="Platform Engineer",
            job_description="Build reliable hiring systems",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude",
            passing_score=50,
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding",
            passing_score=60,
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Priya Nair",
            email="priya.private@example.org",
            normalized_email="priya.private@example.org",
            pipeline_stage="aptitude",
            status="new",
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="3+3=?",
            options={"A": "6", "B": "7"},
            correct_option="A",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        RecruitmentEmailLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _create_released_mcq_attempt(self) -> ApplicantRoundAttempt:
        att = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.round_mcq,
            access_token=f"hashed:abc12345:{self.candidate.id.hex}",
            token_hash="a" * 64,
            token_prefix="abc12345",
            token_expires_at=self.now + timedelta(days=2),
            status="submitted",
            submitted_at=self.now,
            mcq_questions_served=[str(self.q1.id)],
            mcq_answers={str(self.q1.id): "A"},
            mcq_score=100.0,
            autosaved_payload={"_mcq_correct_count": 1},
        )
        mark_attempt_evaluated(str(att.id), "rev@between.indevs.in", "reviewer", "Verified MCQ")
        att, _ = approve_result_release(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            approved_feedback="Clear reasoning and accurate answers.",
            include_score=True,
            reason="Human review complete",
            idempotency_key=f"rel-3d-{att.id}",
        )
        return att

    # ── 1. Zoho CPaaS backend header, outcome & redaction guarantees ──────────

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_zeptomail_no_invented_idempotency_header_and_sanitized_request_id(self, mock_client_cls):
        raw_req_id = f"req-3d\r\n\x1b?token=SUPERSECRETTOKEN&k={FAKE_ZOHO_KEY} priya.private@example.org " + ("x" * 160)
        mock_client = _make_mock_client(
            return_value=_make_response(201, {"request_id": raw_req_id})
        )
        mock_client_cls.return_value = mock_client

        msg = EmailMessage(
            subject="OTP 654321 Verify Account",
            body="Your code is 654321",
            from_email="Between AI <support@between.indevs.in>",
            to=["priya.private@example.org"],
        )
        backend = ZohoCPaaSEmailBackend(fail_silently=False)
        with self.assertLogs("api.services.zeptomail_backend", level="INFO") as logs:
            sent = backend.send_messages([msg])

        self.assertEqual(sent, 1)
        sent_headers = mock_client.post.call_args.kwargs["headers"]
        self.assertEqual(set(sent_headers.keys()), {"Accept", "Content-Type", "Authorization"})
        for h_name in sent_headers:
            self.assertNotIn("idempoten", h_name.lower())

        req_id = backend.last_results[0]["provider_request_id"]
        self.assertEqual(backend.last_results[0]["outcome"], "sent")
        self.assertLessEqual(len(req_id), 128)
        for forbidden in (
            FAKE_ZOHO_KEY,
            "SUPERSECRETTOKEN",
            "priya.private",
            "\r",
            "\n",
            "\x1b",
        ):
            self.assertNotIn(forbidden, req_id)

        joined_logs = "\n".join(logs.output)
        for forbidden in (FAKE_ZOHO_KEY, "Authorization", "priya.private", "654321", "SUPERSECRETTOKEN"):
            self.assertNotIn(forbidden, joined_logs)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_zeptomail_outcome_classification_matrix_and_no_secret_logs(self, mock_client_cls):
        msg = EmailMessage(
            subject="OTP 112233 Secret",
            body="Secret body",
            from_email="Between AI <support@between.indevs.in>",
            to=["priya.private@example.org"],
        )
        backend = ZohoCPaaSEmailBackend(fail_silently=False)

        failed_cases = [
            ("ConnectTimeout", {"side_effect": httpx.ConnectTimeout(f"ct {FAKE_ZOHO_KEY} priya.private@example.org")}),
            ("PoolTimeout", {"side_effect": httpx.PoolTimeout(f"pt {FAKE_ZOHO_KEY} priya.private@example.org")}),
            ("HTTP 400", {"return_value": _make_response(400, {"error": {"code": "SM_100", "message": f"bad {FAKE_ZOHO_KEY}"}})}),
            ("HTTP 422", {"return_value": _make_response(422, {"error": {"code": "SM_122", "message": "invalid field"}})}),
            ("HTTP 500", {"return_value": _make_response(500, json_raises=True)}),
            ("HTTP 503", {"return_value": _make_response(503, {"message": f"down Zoho-enczapikey {FAKE_ZOHO_KEY}"})}),
        ]
        for label, client_kwargs in failed_cases:
            with self.subTest(case=label):
                mock_client_cls.return_value = _make_mock_client(**client_kwargs)
                with self.assertLogs("api.services.zeptomail_backend", level="ERROR") as logs:
                    with self.assertRaises(ZohoCPaaSError) as ctx:
                        backend.send_messages([msg])
                self.assertEqual(ctx.exception.outcome, "failed")
                self.assertEqual(backend.last_results[0]["outcome"], "failed")
                blob = "\n".join(logs.output) + str(ctx.exception) + json.dumps(backend.last_results)
                for forbidden in (FAKE_ZOHO_KEY, "Authorization", "priya.private", "112233"):
                    self.assertNotIn(forbidden, blob)

        unknown_cases = [
            ("ReadTimeout", httpx.ReadTimeout(f"rt {FAKE_ZOHO_KEY} priya.private@example.org")),
            ("WriteTimeout", httpx.WriteTimeout(f"wt {FAKE_ZOHO_KEY} priya.private@example.org")),
            ("TimeoutException", httpx.TimeoutException(f"to {FAKE_ZOHO_KEY} priya.private@example.org")),
        ]
        for label, exc in unknown_cases:
            with self.subTest(case=label):
                mock_client_cls.return_value = _make_mock_client(side_effect=exc)
                with self.assertLogs("api.services.zeptomail_backend", level="ERROR") as logs:
                    with self.assertRaises(ZohoCPaaSError) as ctx:
                        backend.send_messages([msg])
                self.assertEqual(ctx.exception.outcome, "unknown")
                self.assertEqual(backend.last_results[0]["outcome"], "unknown")
                blob = "\n".join(logs.output) + str(ctx.exception) + json.dumps(backend.last_results)
                for forbidden in (FAKE_ZOHO_KEY, "Authorization", "priya.private", "112233"):
                    self.assertNotIn(forbidden, blob)

    def test_sanitize_error_text_redacts_query_tokens_and_control_chars(self):
        raw = f"https://between.indevs.in/test?token=RAW_TOK_789&access_token=ACC_999\x00\nBearer BEAR_111 user@example.org {FAKE_ZOHO_KEY}"
        cleaned = sanitize_error_text(raw, FAKE_ZOHO_KEY)
        for forbidden in ("RAW_TOK_789", "ACC_999", "BEAR_111", "user@example.org", FAKE_ZOHO_KEY, "\x00", "\n"):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn("***@example.org", cleaned)
        self.assertIn("[REDACTED]", cleaned)

    # ── 2. email_service metadata logging & FRONTEND_URL / CTA safety ─────────

    def test_send_email_with_metadata_logs_exception_type_only_and_redacts_keys(self):
        canary = "INTERNAL_CANARY_EXC_TEXT_4455"
        fake_conn = MagicMock()
        fake_conn.last_results = []
        boom = RuntimeError(f"{canary} {FAKE_ZOHO_KEY} {FAKE_BREVO_KEY} priya.private@example.org")

        with patch("api.services.email_service.get_connection", return_value=fake_conn):
            with patch.object(email_service.EmailMultiAlternatives, "send", side_effect=boom):
                with self.assertLogs("api.services.email_service", level="WARNING") as logs:
                    res = email_service.send_email_with_metadata(
                        to_email="priya.private@example.org",
                        subject="Confidential OTP 556677",
                        text_body="Body",
                    )

        self.assertFalse(res["ok"])
        self.assertEqual(res["outcome"], "failed")
        self.assertNotIn(FAKE_ZOHO_KEY, res["error"])
        self.assertNotIn(FAKE_BREVO_KEY, res["error"])
        self.assertNotIn("priya.private", res["error"])

        joined_logs = "\n".join(logs.output)
        self.assertIn("RuntimeError", joined_logs)
        self.assertIn("***@example.org", joined_logs)
        for forbidden in (canary, FAKE_ZOHO_KEY, FAKE_BREVO_KEY, "priya.private", "556677"):
            self.assertNotIn(forbidden, joined_logs)

    @patch("api.services.email_service.send_email", return_value=True)
    def test_follower_sms_failure_logs_exception_type_only(self, _mock_send_email):
        canary = "SMS_CANARY_SECRET_8899"
        with patch("api.models.JobSeekerAccount.objects.filter", side_effect=ValueError(canary)):
            with self.assertLogs("api.services.email_service", level="WARNING") as logs:
                ok = email_service.send_new_job_notification_to_follower(
                    seeker_email="priya.private@example.org",
                    seeker_name="Priya",
                    company_name="Between",
                    job_title="Platform Engineer",
                    session_id="sess-1",
                )
        self.assertTrue(ok)
        joined = "\n".join(logs.output)
        self.assertIn("ValueError", joined)
        self.assertNotIn(canary, joined)

    def test_misconfigured_frontend_url_fails_safely(self):
        bad_urls = [
            "javascript:evil",
            "http://[::1",
            "https://example.com:badport",
            "https://user:pass@evil.example",
            "data:text/html,<script>alert(1)</script>",
            "",
            "   ",
        ]
        for bad in bad_urls:
            with self.subTest(frontend_url=bad):
                with patch.object(email_service, "FRONTEND_URL", bad):
                    with override_settings(FRONTEND_URL=bad, CORS_ALLOWED_ORIGINS=[]):
                        origins = email_service._get_trusted_origins()
                        self.assertEqual(origins, set())
                        self.assertEqual(
                            email_service._safe_http_url("/jobs/applications", fallback=""),
                            "",
                        )
                        self.assertEqual(
                            email_service._safe_http_url(
                                "https://untrusted.example/reset",
                                fallback="",
                                require_trusted_origin=True,
                            ),
                            "",
                        )

    def test_build_between_email_html_and_cta_validator_reject_unsafe_urls(self):
        unsafe_ctas = [
            "javascript:alert(1)",
            "&#106;avascript:alert(1)",
            "&#x6a;avascript:alert(1)",
            "data:text/html,hi",
            "vbscript:msgbox(1)",
            "//evil.example/path",
            "/\\evil.example",
            "http://[::1/bad",
            "https://user:pass@between.indevs.in/test",
            "https://between.indevs.in/\" onclick=\"alert(1)",
            "https://between.indevs.in/ok\nHeader: bad",
        ]
        for bad_cta in unsafe_ctas:
            with self.subTest(cta=bad_cta):
                self.assertEqual(email_service._validate_rendered_cta_url(bad_cta), "")
                rendered = email_service.build_between_email_html(
                    title="Test",
                    subtitle="Sub",
                    body_content_html="<p>Body</p>",
                    cta_text="Open",
                    cta_url=bad_cta,
                )
                self.assertNotIn("href=", rendered.replace('href="mailto:support@between.indevs.in"', ""))

        valid_cta = "https://between.indevs.in/assessment?round=1&amp;mode=secure"
        rendered_ok = email_service.build_between_email_html(
            title="Test",
            subtitle="Sub",
            body_content_html="<p>Body</p>",
            cta_text="Start",
            cta_url=valid_cta,
        )
        self.assertIn(f'href="{valid_cta}"', rendered_ok)

    # ── 3. Proctoring retention cleanup (dry-run, real, idempotent, preserves scores)

    def test_retention_cleanup_preserves_answers_scores_and_is_idempotent(self):
        exp_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.round_mcq,
            access_token="hashed:exp00001:aaa",
            token_hash="b" * 64,
            token_prefix="exp00001",
            token_expires_at=self.now + timedelta(days=1),
            status="evaluated",
            mcq_score=87.5,
            mcq_answers={str(self.q1.id): "A"},
            overall_score=87.5,
        )
        code_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.round_coding,
            access_token="hashed:cod00002:bbb",
            token_hash="c" * 64,
            token_prefix="cod00002",
            token_expires_at=self.now + timedelta(days=1),
            status="submitted",
            coding_submissions=[{"slug": "two-sum", "language": "python", "code": "def f(): return 1"}],
            coding_score=None,
        )
        active_cand = Candidate.objects.create(
            session=self.session,
            name="Active User",
            email="active.user@example.org",
            normalized_email="active.user@example.org",
        )
        active_attempt = ApplicantRoundAttempt.objects.create(
            candidate=active_cand,
            round=self.round_mcq,
            access_token="hashed:act00003:ccc",
            token_hash="d" * 64,
            token_prefix="act00003",
            token_expires_at=self.now + timedelta(days=3),
            status="pending",
        )

        exp_rec = ProctoringRecording.objects.create(
            attempt=exp_attempt,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=19.076,
            initial_lng=72.877,
            initial_accuracy_m=20.0,
            latest_lat=19.076,
            latest_lng=72.877,
            latest_accuracy_m=20.0,
            location_drift_m=5.0,
            location_history=[{"lat": 19.076, "lng": 72.877}],
            browser_info={"ua": "ExpiredUA"},
            retention_expires_at=self.now - timedelta(days=2),
        )
        exp_consent = ProctoringConsent.objects.create(
            candidate=self.candidate,
            attempt=exp_attempt,
            policy_version="2026-12-v1",
            location_mode="required_gps",
            location_purpose="Verification",
            policy_snapshot={"policy_version": "2026-12-v1", "retention_days": 30},
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            accommodation_note="Private note",
            ip_address="203.0.113.55",
            user_agent="ExpiredUA/1.0",
        )
        ProctoringConsent.objects.filter(pk=exp_consent.pk).update(
            accepted_at=self.now - timedelta(days=40)
        )

        act_rec = ProctoringRecording.objects.create(
            attempt=active_attempt,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=12.971,
            initial_lng=77.594,
            initial_accuracy_m=15.0,
            latest_lat=12.971,
            latest_lng=77.594,
            latest_accuracy_m=15.0,
            location_history=[],
            browser_info={"ua": "ActiveUA"},
            retention_expires_at=self.now + timedelta(days=20),
        )
        act_consent = ProctoringConsent.objects.create(
            candidate=active_cand,
            attempt=active_attempt,
            policy_version="2026-12-v1",
            location_mode="required_gps",
            location_purpose="Active verification",
            policy_snapshot={"policy_version": "2026-12-v1", "retention_days": 30},
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            accommodation_note="Keep note",
            ip_address="192.0.2.88",
            user_agent="ActiveUA/1.0",
        )

        # Dry-run via management command leaves data untouched.
        buf = StringIO()
        call_command("cleanup_expired_proctoring_data", "--dry-run", stdout=buf)
        dry_json = json.loads(buf.getvalue())
        self.assertTrue(dry_json["dry_run"])
        self.assertEqual(dry_json["recordings_purged"], 1)
        self.assertEqual(dry_json["consents_anonymized"], 1)
        exp_rec.refresh_from_db()
        self.assertEqual(exp_rec.initial_lat, 19.076)
        self.assertEqual(AdminAuditLog.objects.filter(action="proctoring_retention_cleanup").count(), 0)

        # Real run clears expired metadata only.
        res1 = purge_expired_proctoring_location_data(now=self.now, dry_run=False)
        self.assertEqual(res1["recordings_purged"], 1)
        self.assertEqual(res1["consents_anonymized"], 1)

        exp_rec.refresh_from_db()
        self.assertIsNone(exp_rec.initial_lat)
        self.assertIsNone(exp_rec.latest_lng)
        self.assertEqual(exp_rec.location_history, [])
        self.assertEqual(exp_rec.browser_info, {})
        self.assertEqual(exp_rec.recording_status, "deleted")
        self.assertEqual(exp_rec.deletion_reason, "retention_expired")

        exp_consent.refresh_from_db()
        self.assertEqual(exp_consent.ip_address, "")
        self.assertEqual(exp_consent.user_agent, "")
        self.assertEqual(exp_consent.accommodation_note, "")
        self.assertTrue(exp_consent.policy_snapshot.get("retention_anonymized"))

        # Unexpired recording/consent untouched.
        act_rec.refresh_from_db()
        self.assertEqual(act_rec.initial_lat, 12.971)
        self.assertIsNone(act_rec.deleted_at)
        act_consent.refresh_from_db()
        self.assertEqual(act_consent.ip_address, "192.0.2.88")
        self.assertEqual(act_consent.accommodation_note, "Keep note")

        # Assessment answers, scores, Candidate, and ApplicantRoundAttempt preserved.
        exp_attempt.refresh_from_db()
        self.assertEqual(exp_attempt.status, "evaluated")
        self.assertEqual(exp_attempt.mcq_score, 87.5)
        self.assertEqual(exp_attempt.mcq_answers, {str(self.q1.id): "A"})
        self.assertEqual(exp_attempt.overall_score, 87.5)
        code_attempt.refresh_from_db()
        self.assertEqual(len(code_attempt.coding_submissions), 1)
        self.assertTrue(Candidate.objects.filter(pk=self.candidate.pk).exists())
        self.assertTrue(ApplicantRoundAttempt.objects.filter(pk=exp_attempt.pk).exists())

        # Audit log contains counts only (zero coords / IP).
        audit = AdminAuditLog.objects.get(action="proctoring_retention_cleanup")
        self.assertNotIn("19.076", json.dumps(audit.details))
        self.assertNotIn("203.0.113.55", json.dumps(audit.details))

        # Repeat run is strictly idempotent.
        res2 = purge_expired_proctoring_location_data(now=self.now, dry_run=False)
        self.assertEqual(res2["recordings_purged"], 0)
        self.assertEqual(res2["consents_anonymized"], 0)
        self.assertEqual(AdminAuditLog.objects.filter(action="proctoring_retention_cleanup").count(), 1)

    # ── 4. Phase 3B email reliability & audit log secrecy checks ──────────────

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_phase3b_unknown_delivery_stale_sending_slow_worker_and_clean_audits(self, mock_client_cls):
        att = self._create_released_mcq_attempt()

        # Unknown delivery on ReadTimeout -> 504, blocks blind retry.
        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ReadTimeout(f"timeout {FAKE_ZOHO_KEY} priya.private@example.org")
        )
        summary, _replayed, status = send_approved_result_email(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            idempotency_key="p3d-orig-key",
        )
        self.assertEqual(status, 504)
        self.assertEqual(summary["email_status"], "unknown_delivery")
        self.assertEqual(summary["release_state"], "released")

        with self.assertRaises(ResultReleaseError) as ctx_blk:
            send_approved_result_email(
                str(att.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                idempotency_key="p3d-blind-retry",
            )
        self.assertEqual(ctx_blk.exception.code, "email_delivery_unknown")

        # Stale `sending` detection & queue bucket surfacing.
        payload = dict(att.autosaved_payload)
        meta = dict(payload["_result_release"])
        meta["email_status"] = "sending"
        meta["email_claimed_at"] = (self.now - timedelta(minutes=15)).isoformat()
        payload["_result_release"] = meta
        att.autosaved_payload = payload
        att.save(update_fields=["autosaved_payload"])
        att.refresh_from_db()
        self.assertTrue(is_email_sending_stale(get_release_meta(att)))
        self.assertEqual(compute_release_state(att), "release_failed")
        self.assertEqual(compute_queue_bucket(att), "failed_email_delivery")

        with self.assertRaises(ResultReleaseError) as ctx_stale:
            send_approved_result_email(
                str(att.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
            )
        self.assertEqual(ctx_stale.exception.code, "email_in_progress")
        self.assertTrue(ctx_stale.exception.data.get("stale_sending"))

        # Unlock via reconcile_email_delivery and verify slow-worker guard preserves sent.
        reconcile_email_delivery(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            resolution="mark_failed_for_retry",
            reason="Verified absent in Zoho logs",
        )

        def _late_timeout(*args, **kwargs):
            reconcile_email_delivery(
                str(att.id),
                "super@between.indevs.in",
                "super_admin",
                resolution="mark_sent",
                reason="Confirmed delivered in Zoho logs",
                provider_request_id="zoho-3d-race-88",
            )
            raise httpx.WriteTimeout("late write timeout")

        mock_client_cls.return_value = _make_mock_client(side_effect=_late_timeout)
        race_summary, _, race_status = send_approved_result_email(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            idempotency_key="p3d-race-key",
        )
        self.assertEqual(race_status, 200)
        self.assertEqual(race_summary["email_status"], "sent")
        self.assertTrue(race_summary.get("reconciled_concurrently"))
        att.refresh_from_db()
        self.assertEqual(get_release_meta(att)["email_status"], "sent")
        self.assertEqual(get_release_meta(att)["email_provider_request_id"], "zoho-3d-race-88")

        # Audit logs & email logs contain zero secrets, raw tokens, token_hash, or GPS keys.
        audit_blob = json.dumps(
            list(AdminAuditLog.objects.filter(target_id=str(att.id)).values("details"))
        )
        email_blob = json.dumps(
            list(RecruitmentEmailLog.objects.filter(attempt=att).values("rendered_html", "error_summary", "metadata"))
        )
        for forbidden in (FAKE_ZOHO_KEY, FAKE_BREVO_KEY, "a" * 64, "initial_lat", "initial_lng"):
            self.assertNotIn(forbidden, audit_blob)
            self.assertNotIn(forbidden, email_blob)
        self.assertNotIn("priya.private@example.org", audit_blob)
