"""Phase 3E Closure Regression Tests (Tasks 2, 3, 4, 5, 6, 7)."""

import io
import json
import os
import subprocess
import sys
import unittest
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    CodingProblem,
    Company,
    DeveloperAccount,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    ProctoringConsent,
    Session,
    SessionRound,
    Webhook,
    WebhookDeliveryLog,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    manual_verify_coding_attempt,
    mark_attempt_evaluated,
)
from api.services.notification_service import notify_followers_of_new_job
from api.services.piston_sandbox import SandboxUnavailableError, execute_in_piston
from api.services.ssrf_guard import SSRFBlockedError, deliver_webhook_safe, validate_outbound_https_url
from api.views import admin_reviews, ingest as ingest_views, password_reset as pw_views, round_views
from api.views.developer import webhooks as dev_webhooks

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Phase3EClosureTests(unittest.TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.company = Company.objects.create(
            name="P3E Corp",
            email=f"p3e-comp-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=pw_views.pwd_context.hash("RecruiterPass1!"),
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="p3e-key",
            secret_key=f"sk_p3e_{uuid.uuid4().hex}",
            public_key=f"pk_p3e_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.dev = DeveloperAccount.objects.create(
            company_name="P3E Dev",
            full_name="P3E Developer",
            email=f"p3e-dev-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=pw_views.pwd_context.hash("DevOldPass1!"),
        )
        self.session = Session.objects.create(
            company=self.company,
            name="P3E Hiring",
            job_title="Platform Engineer",
            job_description="Build reliable systems",
            status="active",
        )
        self.problem = CodingProblem.objects.create(
            slug=f"p3e-prob-{uuid.uuid4().hex[:6]}",
            title="Identity",
            difficulty="Easy",
            description="Return x",
            examples=[],
            constraints="",
            starter_code={"python": "def solve(x):\n    return x"},
            test_cases=[{"input": {"x": 1}, "expected_output": 1}],
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_number=1,
            name="Coding Round",
            round_type="coding",
            time_limit_minutes=30,
            late_grace_seconds=60,
            coding_problems=[{"slug": self.problem.slug}],
            proctoring_policy={"location_mode": "off"},
        )
        self.q_mcq = MCQQuestion.objects.create(
            category="general",
            question_text="2+2?",
            options={"A": "3", "B": "4"},
            correct_option="B",
            tags=[str(self.session.id)],
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_number=2,
            name="MCQ Round",
            round_type="mcq",
            time_limit_minutes=20,
            late_grace_seconds=30,
            mcq_question_count=1,
            proctoring_policy={"location_mode": "off"},
        )
        self.round_iv = SessionRound.objects.create(
            session=self.session,
            round_number=3,
            name="IV Round",
            round_type="interview",
            time_limit_minutes=15,
            late_grace_seconds=30,
            interview_questions=[{"q": "Explain TLS.", "expected_keywords": ["cert"]}],
            proctoring_policy={"location_mode": "off"},
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="P3E Candidate",
            email=f"p3e-cand-{uuid.uuid4().hex[:6]}@example.com",
        )
        self.seeker = JobSeekerAccount.objects.create(
            email=self.candidate.email,
            full_name="P3E Candidate",
            password_hash="x",
            resume_data={"followed_companies": [str(self.company.id)]},
            is_active=True,
        )

    def _grant_consent(self, att):
        ProctoringConsent.objects.create(
            candidate=att.candidate,
            attempt=att,
            policy_version="v1",
            location_mode="off",
            location_purpose="Not required",
            consent_camera=True,
            consent_microphone=True,
            consent_location=False,
            consent_recording=True,
            accepted_at=timezone.now(),
        )

    def _dev_jwt(self):
        return jwt.encode(
            {"developer_id": str(self.dev.id), "email": self.dev.email, "exp": timezone.now() + timedelta(minutes=10)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

    def _admin_jwt(self, role="hiring_manager"):
        return jwt.encode(
            {
                "company_id": "admin",
                "email": "hm@between.example",
                "role": role,
                "is_admin": True,
                "exp": timezone.now() + timedelta(minutes=10),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

    # ── Task 2: Opt-in external code execution & manual coding review path ───

    def test_code_exec_opt_in_default_off_does_not_lock_attempt(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_consent(att)

        for val in (None, "", "false", "0", "maybe", "enabled"):
            env_patch = {} if val is None else {"ENABLE_EXTERNAL_CODE_EXECUTION": val}
            with patch.dict(os.environ, env_patch, clear=False) as env, patch(
                "api.services.piston_sandbox.requests.post"
            ) as mock_post:
                if val is None:
                    env.pop("ENABLE_EXTERNAL_CODE_EXECUTION", None)
                with self.assertRaises(SandboxUnavailableError):
                    execute_in_piston("def solve(x): return x", "python", [{"input": {"x": 1}}], func_name="solve")
                resp = round_views.run_code(
                    self.factory.post(
                        "/api/v1/test/run-code",
                        data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": self.problem.slug}),
                        content_type="application/json",
                        HTTP_AUTHORIZATION=f"Bearer {raw}",
                    )
                )
                self.assertEqual(resp.status_code, 503)
                mock_post.assert_not_called()

        att.refresh_from_db()
        self.assertIsNone(att.locked_at)
        self.assertEqual(att.status, "pending")

        # Candidate can still submit -> pending_verification -> manual review -> evaluate -> approve release
        sub_resp = round_views.submit_coding(
            self.factory.post(
                "/api/v1/test/submit-coding",
                data=json.dumps({"submissions": [{"slug": self.problem.slug, "language": "python", "code": "def solve(x): return x", "all_passed": True}]}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {raw}",
            )
        )
        self.assertEqual(sub_resp.status_code, 200)
        att.refresh_from_db()
        self.assertIsNone(att.coding_score)
        self.assertEqual(att.autosaved_payload.get("_coding_verification_status"), "pending_verification")

        # Cannot evaluate before manual verification
        with self.assertRaises(ResultReleaseError):
            mark_attempt_evaluated(str(att.id), "hm@between.example", "hiring_manager")

        # support_admin denied, hiring_manager succeeds via view
        r_denied = admin_reviews.review_verify_coding(
            self.factory.post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/verify-coding",
                data=json.dumps({"score": 82, "note": "Good logic", "confirmed": True}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt('support_admin')}",
            ),
            str(att.id),
        )
        self.assertEqual(r_denied.status_code, 403)

        r_ok = admin_reviews.review_verify_coding(
            self.factory.post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/verify-coding",
                data=json.dumps({"score": 82.5, "note": "Reviewed manually; correct complexity", "confirmed": True}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt('hiring_manager')}",
            ),
            str(att.id),
        )
        self.assertEqual(r_ok.status_code, 200)
        att.refresh_from_db()
        self.assertEqual(att.coding_score, 82.5)
        self.assertTrue(att.coding_submissions[0]["verified"])

        # Now eligible for evaluate -> explicit release approval
        mark_attempt_evaluated(str(att.id), "hm@between.example", "hiring_manager", note="Ready")
        rel_att, _ = approve_result_release(
            str(att.id), "hm@between.example", "hiring_manager", confirmed=True, include_score=True, approved_feedback="Strong submission."
        )
        self.assertEqual(rel_att.autosaved_payload["_result_release"]["release_state"], "released")

    # ── Task 3: SSRF Guard on webhooks & delivery ────────────────────────────

    def test_ssrf_blocks_http_private_loopback_metadata_ipv6_and_dns_mixed(self):
        bad_urls = [
            "http://example.com/hook",
            "https://localhost/hook",
            "https://127.0.0.1/hook",
            "https://169.254.169.254/latest/meta-data/",
            "https://10.0.0.1/hook",
            "https://192.168.1.1/hook",
            "https://172.16.0.5/hook",
            "https://[::1]/hook",
            "https://user:pass@example.com/hook",
            "https://example.com:8443/hook",
        ]
        for u in bad_urls:
            with self.subTest(url=u):
                with self.assertRaises(SSRFBlockedError):
                    validate_outbound_https_url(u)

        # Dual-record DNS where one IP is public and one is metadata MUST be rejected
        mixed_dns = [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("169.254.169.254", 443)),
        ]
        with patch("api.services.ssrf_guard.socket.getaddrinfo", return_value=mixed_dns):
            with self.assertRaises(SSRFBlockedError):
                validate_outbound_https_url("https://mixed.example/hook")

        # IPv6 transition/tunnel ranges (6to4, Teredo, NAT64) MUST be rejected
        for transition_ip in ("2002:a9fe:a9fe::", "2002:7f00:1::", "2001::1", "64:ff9b::169.254.169.254"):
            with self.subTest(transition_ip=transition_ip):
                dns = [(10, 1, 6, "", (transition_ip, 443, 0, 0))]
                with patch("api.services.ssrf_guard.socket.getaddrinfo", return_value=dns):
                    with self.assertRaises(SSRFBlockedError):
                        validate_outbound_https_url("https://tunnel.example/hook")

        # Webhook creation and PATCH reject SSRF URLs; IPv4-mapped IPv6 blocked
        mapped_dns = [(10, 1, 6, "", ("::ffff:127.0.0.1", 443, 0, 0))]
        with patch("api.services.ssrf_guard.socket.getaddrinfo", return_value=mapped_dns):
            r_create = dev_webhooks.webhooks_root(
                self.factory.post(
                    "/api/developer/webhooks",
                    data=json.dumps({"url": "https://rebind.example/hook", "events": ["resume.parsed"]}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt()}",
                )
            )
            self.assertEqual(r_create.status_code, 400)

        # test_webhook never follows redirects and never returns or stores external response body
        wh = Webhook.objects.create(developer=self.dev, url="https://hooks.example/cb", events=["resume.parsed"], secret="s")
        with patch(
            "api.services.ssrf_guard.safe_pinned_https_request",
            return_value=(200, b"SECRET_EXTERNAL_BODY_SHOULD_NOT_LEAK", "text/plain"),
        ) as mock_req:
            status_code, err = deliver_webhook_safe(wh, "test", {"ok": True})
        self.assertEqual(status_code, 200)
        self.assertIsNone(err)
        mock_req.assert_called_once()

        with patch("api.services.ssrf_guard.safe_pinned_https_request", return_value=(302, b"redirect", "text/plain")):
            r_test = dev_webhooks.test_webhook(
                self.factory.post(f"/api/developer/webhooks/{wh.id}/test", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt()}"),
                str(wh.id),
            )
        self.assertEqual(r_test.status_code, 200)
        body = json.loads(r_test.content)["data"]
        self.assertFalse(body["delivered"])
        self.assertNotIn("response_body", body)
        self.assertNotIn("redirect", r_test.content.decode("utf-8"))
        log = WebhookDeliveryLog.objects.filter(webhook=wh).first()
        self.assertIsNone(log.response_body)

        # Ensure real HTTP redirect-target / IP pinning uses pinned IP in _PinnedHTTPSConnection
        public_dns = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("api.services.ssrf_guard.socket.getaddrinfo", return_value=public_dns) as mock_dns, patch(
            "api.services.ssrf_guard._PinnedHTTPSConnection"
        ) as mock_conn_cls:
            mock_conn = mock_conn_cls.return_value
            mock_resp = MagicMock(status=200)
            mock_resp.getheader.return_value = "text/plain"
            mock_resp.read.return_value = b"ok"
            mock_conn.getresponse.return_value = mock_resp
            from api.services.ssrf_guard import safe_pinned_https_request

            code, _b, _ct = safe_pinned_https_request("POST", "https://hooks.example/cb", body=b"{}")
            self.assertEqual(code, 200)
            self.assertEqual(mock_dns.call_count, 1)
            self.assertEqual(mock_conn_cls.call_args.args[0], "93.184.216.34")
            self.assertEqual(mock_conn_cls.call_args.args[1], "hooks.example")

    # ── Task 4: Developer reset isolation + ingest.py CSV/JSON/XLSX + no token ──

    def test_developer_password_reset_uses_developer_account_only(self):
        # Company with same email as a developer must NOT be reset via developer portal
        shared_email = f"shared-{uuid.uuid4().hex[:6]}@example.com"
        comp_shared = Company.objects.create(
            name="Shared Recruiter Co",
            email=shared_email,
            password_hash=pw_views.pwd_context.hash("RecruiterOriginal1!"),
        )
        with patch("api.views.password_reset.send_email") as mock_send:
            r_forgot = pw_views.forgot_password_developer(
                self.factory.post("/api/developer/auth/forgot-password", data=json.dumps({"email": shared_email}), content_type="application/json")
            )
        self.assertEqual(r_forgot.status_code, 200)
        mock_send.assert_not_called()

        # Developer token resets ONLY DeveloperAccount, never Company
        dev_tok = pw_views._make_reset_token(self.dev.id, "developer")
        comp_tok_as_dev = pw_views._make_reset_token(comp_shared.id, "developer")
        r_cross = pw_views.reset_password_developer(
            self.factory.post("/api/developer/auth/reset-password", data=json.dumps({"token": comp_tok_as_dev, "new_password": "HackedPassword1!"}), content_type="application/json")
        )
        self.assertEqual(r_cross.status_code, 404)
        comp_shared.refresh_from_db()
        self.assertTrue(pw_views.pwd_context.verify("RecruiterOriginal1!", comp_shared.password_hash))

        r_ok = pw_views.reset_password_developer(
            self.factory.post("/api/developer/auth/reset-password", data=json.dumps({"token": dev_tok, "new_password": "DevNewPassword1!"}), content_type="application/json")
        )
        self.assertEqual(r_ok.status_code, 200)
        self.dev.refresh_from_db()
        self.assertTrue(pw_views.pwd_context.verify("DevNewPassword1!", self.dev.password_hash))

    def test_ingest_ats_import_csv_json_xlsx_without_nameerror(self):
        csv_bytes = b"name,email,phone,location,experience_years,skills\nAda,ada@example.com,9999999999,Remote,3,python;django\n"
        json_bytes = json.dumps([{"name": "Grace", "email": "grace@example.com", "phone": "8888888888", "location": "BLR", "experience_years": 5, "skills": "python;sql"}]).encode("utf-8")
        xlsx_buf = io.BytesIO()
        pd.DataFrame([{"name": "Linus", "email": "linus@example.com", "phone": "7777777777", "location": "Remote", "experience_years": 10, "skills": "c;linux"}]).to_excel(xlsx_buf, index=False)
        xlsx_bytes = xlsx_buf.getvalue()

        fake_norm = MagicMock()
        async def _norm(skills):
            return [s for s in skills if s]
        fake_norm.normalize = _norm

        with patch("api.views.ingest.SkillNormalizationAgent", return_value=fake_norm):
            for fmt, fname, content in (
                ("csv", "c.csv", csv_bytes),
                ("json", "j.json", json_bytes),
                ("xlsx", "x.xlsx", xlsx_bytes),
            ):
                with self.subTest(fmt=fmt):
                    up = SimpleUploadedFile(fname, content)
                    resp = ingest_views.ats_import(
                        self.factory.post(
                            "/api/v1/ingest/ats-import",
                            data={"format": fmt, "session_id": str(self.session.id), "file": up},
                            HTTP_X_API_KEY=self.api_key.secret_key,
                        )
                    )
                    self.assertEqual(resp.status_code, 200)
                    data = json.loads(resp.content)["data"]
                    self.assertEqual(data["imported"], 1)
                    self.assertEqual(data["failed"], 0)

    def test_get_applicant_results_includes_attempt_id_without_raw_token(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        resp = round_views.get_applicant_results(
            self.factory.get(f"/api/v1/sessions/{self.session.id}/results", HTTP_X_API_KEY=self.api_key.secret_key),
            str(self.session.id),
        )
        self.assertEqual(resp.status_code, 200)
        raw_txt = resp.content.decode("utf-8")
        self.assertNotIn(raw, raw_txt)
        a_row = json.loads(resp.content)["data"][0]["attempts"][0]
        self.assertEqual(a_row["attempt_id"], str(att.id))
        self.assertNotIn("access_token", a_row)

    # ── Task 5: Notification failure + retry sends ZERO duplicate emails ─────

    def test_notify_followers_db_failure_then_retry_sends_no_duplicate_email(self):
        with patch("api.services.notification_service.Notification.objects.create", side_effect=RuntimeError("db blip")), patch(
            "api.services.notification_service.send_new_job_notification_to_follower"
        ) as mock_mail:
            notify_followers_of_new_job(self.session)
        mock_mail.assert_not_called()
        self.assertEqual(Notification.objects.filter(seeker=self.seeker, type="new_match").count(), 0)

        with patch("api.services.notification_service.send_new_job_notification_to_follower") as mock_mail:
            notify_followers_of_new_job(self.session)
            notify_followers_of_new_job(self.session)
        self.assertEqual(mock_mail.call_count, 1)
        self.assertEqual(Notification.objects.filter(seeker=self.seeker, type="new_match").count(), 1)

    # ── Task 6: Server-side deadline enforcement across all endpoints ────────

    def test_server_side_deadline_enforcement(self):
        # MCQ expired by started_at + time_limit_minutes + late_grace_seconds
        att_m, raw_m, _ = issue_round_invitation(self.candidate, self.round_mcq)
        self._grant_consent(att_m)
        att_m.status = "in_progress"
        att_m.mcq_questions_served = [str(self.q_mcq.id)]
        att_m.started_at = timezone.now() - timedelta(minutes=25)
        att_m.save()
        self.assertEqual(
            round_views.get_mcq_questions(self.factory.get("/api/v1/test/mcq-questions", HTTP_AUTHORIZATION=f"Bearer {raw_m}")).status_code,
            403,
        )
        r_sub_m = round_views.submit_mcq(
            self.factory.post("/api/v1/test/submit-mcq", data=json.dumps({"answers": {str(self.q_mcq.id): "B"}}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_m}")
        )
        self.assertEqual(r_sub_m.status_code, 403)
        self.assertEqual(json.loads(r_sub_m.content)["data"]["code"], "deadline_exceeded")

        # Coding expired
        att_c, raw_c, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_consent(att_c)
        att_c.status = "in_progress"
        att_c.started_at = timezone.now() - timedelta(minutes=35)
        att_c.save()
        self.assertEqual(
            round_views.get_coding_problems(self.factory.get("/api/v1/test/coding-problems", HTTP_AUTHORIZATION=f"Bearer {raw_c}")).status_code,
            403,
        )
        self.assertEqual(
            round_views.run_code(
                self.factory.post("/api/v1/test/run-code", data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": self.problem.slug}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_c}")
            ).status_code,
            403,
        )
        self.assertEqual(
            round_views.submit_coding(
                self.factory.post("/api/v1/test/submit-coding", data=json.dumps({"submissions": []}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_c}")
            ).status_code,
            403,
        )

        # Interview expired by round deadline_at
        self.round_iv.deadline_at = timezone.now() - timedelta(minutes=5)
        self.round_iv.save(update_fields=["deadline_at"])
        att_i, raw_i, _ = issue_round_invitation(self.candidate, self.round_iv)
        self._grant_consent(att_i)
        self.assertEqual(
            round_views.get_interview_questions(self.factory.get("/api/v1/test/interview-questions", HTTP_AUTHORIZATION=f"Bearer {raw_i}")).status_code,
            403,
        )
        self.assertEqual(
            round_views.submit_interview_answer(
                self.factory.post("/api/v1/test/submit-interview-answer", data=json.dumps({"question_index": 0, "answer_text": "hi"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_i}")
            ).status_code,
            403,
        )
        self.assertEqual(
            round_views.finalize_interview(
                self.factory.post("/api/v1/test/finalize-interview", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_i}")
            ).status_code,
            403,
        )
        # transcribe_audio rejects expired interview attempt (403) and wrong round type (403, reconciled stricter)
        self.assertEqual(
            round_views.transcribe_audio(
                self.factory.post("/api/v1/test/transcribe-audio", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_i}")
            ).status_code,
            403,
        )
        self.assertEqual(
            round_views.transcribe_audio(
                self.factory.post("/api/v1/test/transcribe-audio", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_m}")
            ).status_code,
            403,
        )
        # Cross-round type enforcement: MCQ token rejected on submit_coding and finalize_interview (403, reconciled stricter)
        self.assertEqual(
            round_views.submit_coding(
                self.factory.post("/api/v1/test/submit-coding", data=json.dumps({"submissions": []}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_m}")
            ).status_code,
            403,
        )
        self.assertEqual(
            round_views.finalize_interview(
                self.factory.post("/api/v1/test/finalize-interview", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_m}")
            ).status_code,
            403,
        )
        # Locked interview attempt rejected on transcribe_audio (409)
        att_i.locked_at = timezone.now()
        att_i.status = "submitted"
        att_i.save(update_fields=["locked_at", "status"])
        self.assertEqual(
            round_views.transcribe_audio(
                self.factory.post("/api/v1/test/transcribe-audio", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw_i}")
            ).status_code,
            409,
        )

    # ── Task 7: Production settings fail closed ──────────────────────────────

    def test_production_settings_fail_closed_for_hosts_and_short_jwt(self):
        base = dict(os.environ)
        base.update({"DEBUG": "false", "GEMINI_API_KEY": "test-g", "DATABASE_URL": "sqlite:///:memory:", "PYTHONPATH": BACKEND_DIR})

        def _load(extra):
            env = dict(base)
            env.update(extra)
            return subprocess.run(
                [sys.executable, "-c", "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; import vishleshan_backend.settings as s; print('OK', s.ALLOWED_HOSTS, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, s.SECURE_PROXY_SSL_HEADER[0])"],
                env=env, capture_output=True, text=True, cwd=BACKEND_DIR, timeout=30,
            )

        self.assertNotEqual(_load({"JWT_SECRET": "short-key", "ALLOWED_HOSTS": "between.indevs.in"}).returncode, 0)
        self.assertNotEqual(_load({"JWT_SECRET": "a" * 32, "ALLOWED_HOSTS": "*"}).returncode, 0)
        self.assertNotEqual(_load({"JWT_SECRET": "a" * 32, "ALLOWED_HOSTS": ""}).returncode, 0)
        ok_proc = _load({"JWT_SECRET": "a" * 32, "ALLOWED_HOSTS": "api.between.indevs.in"})
        self.assertEqual(ok_proc.returncode, 0, msg=ok_proc.stderr)
        self.assertIn("OK ['api.between.indevs.in'] True True HTTP_X_FORWARDED_PROTO", ok_proc.stdout)

    # ── Phase 3F Task 4: manual_verify_coding_attempt hardening ──────────────

    def test_manual_verify_coding_rejects_locked_states_deleted_and_empty(self):
        # 1. Empty coding_submissions rejected (409, empty_submissions)
        att_empty, _raw_e, _ = issue_round_invitation(self.candidate, self.round_coding)
        att_empty.status = "submitted"
        att_empty.submitted_at = timezone.now()
        att_empty.locked_at = timezone.now()
        att_empty.coding_submissions = []
        att_empty.save()
        with self.assertRaises(ResultReleaseError) as ctx_empty:
            manual_verify_coding_attempt(
                str(att_empty.id), "hm@between.example", "hiring_manager", score=70, note="Empty check", confirmed=True
            )
        self.assertEqual(ctx_empty.exception.status_code, 409)
        self.assertEqual(ctx_empty.exception.code, "empty_submissions")
        att_empty.refresh_from_db()
        self.assertIsNone(att_empty.coding_score)

        # 2. pending_release rejected (409, release_locked)
        att_empty.coding_submissions = [{"slug": self.problem.slug, "language": "python", "code": "def solve(x): return x"}]
        att_empty.status = "evaluated"
        att_empty.autosaved_payload = {"_result_release": {"release_state": "pending_release"}}
        att_empty.save()
        with self.assertRaises(ResultReleaseError) as ctx_pr:
            manual_verify_coding_attempt(
                str(att_empty.id), "hm@between.example", "hiring_manager", score=80, note="Edit attempt", confirmed=True
            )
        self.assertEqual(ctx_pr.exception.status_code, 409)
        self.assertEqual(ctx_pr.exception.code, "release_locked")
        att_empty.refresh_from_db()
        self.assertIsNone(att_empty.coding_score)

        # 3. released rejected (409, release_locked)
        att_empty.autosaved_payload = {"_result_release": {"release_state": "released"}}
        att_empty.save(update_fields=["autosaved_payload"])
        with self.assertRaises(ResultReleaseError) as ctx_rel:
            manual_verify_coding_attempt(
                str(att_empty.id), "hm@between.example", "hiring_manager", score=90, note="Post release edit", confirmed=True
            )
        self.assertEqual(ctx_rel.exception.status_code, 409)
        self.assertEqual(ctx_rel.exception.code, "release_locked")
        att_empty.refresh_from_db()
        self.assertIsNone(att_empty.coding_score)

        # 4. Deleted candidate rejected (404, candidate_deleted)
        del_cand = Candidate.objects.create(
            session=self.session,
            name="Deleted Dev",
            email=f"p3f-del-{uuid.uuid4().hex[:6]}@example.com",
            normalized_email=f"p3f-del-{uuid.uuid4().hex[:6]}@example.com",
            deleted_at=timezone.now(),
        )
        att_del, _raw_d, _ = issue_round_invitation(del_cand, self.round_coding)
        att_del.status = "submitted"
        att_del.submitted_at = timezone.now()
        att_del.locked_at = timezone.now()
        att_del.coding_submissions = [{"slug": self.problem.slug, "language": "python", "code": "def solve(x): return x"}]
        att_del.save()
        with self.assertRaises(ResultReleaseError) as ctx_del:
            manual_verify_coding_attempt(
                str(att_del.id), "hm@between.example", "hiring_manager", score=75, note="Deleted check", confirmed=True
            )
        self.assertEqual(ctx_del.exception.status_code, 404)
        self.assertEqual(ctx_del.exception.code, "candidate_deleted")
        att_del.refresh_from_db()
        self.assertIsNone(att_del.coding_score)
