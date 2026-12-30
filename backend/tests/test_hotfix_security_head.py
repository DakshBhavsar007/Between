"""Regression tests for Phase 3F migration-free security hotfix on HEAD (0d175a4)."""

import json
import os
import secrets
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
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
    ProctoringConsent,
    Session,
    SessionRound,
    Webhook,
)
from api.services import linkedin_scraper, piston_sandbox, twofactor_service
from api.services.assessment_invitation_service import issue_round_invitation
from api.views import password_reset as pw_views
from api.views import round_views, seeker_resume_builder, verification
from api.views.developer import webhooks as dev_webhooks


class HotfixSecurityHeadTests(TestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.company_a = Company.objects.create(
            name="Company A",
            email=f"comp-a-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=pw_views.pwd_context.hash("RecA1234!"),
        )
        self.key_a = APIKey.objects.create(
            company=self.company_a,
            key_name="Key A",
            secret_key=f"sk_a_{uuid.uuid4().hex}",
            public_key=f"pk_a_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.company_b = Company.objects.create(
            name="Company B",
            email=f"comp-b-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=pw_views.pwd_context.hash("RecB1234!"),
        )
        self.key_b = APIKey.objects.create(
            company=self.company_b,
            key_name="Key B",
            secret_key=f"sk_b_{uuid.uuid4().hex}",
            public_key=f"pk_b_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.dev = DeveloperAccount.objects.create(
            company_name="Dev Co",
            full_name="Dev Person",
            email=f"dev-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=pw_views.pwd_context.hash("DevOld123!"),
        )
        self.session_a = Session.objects.create(
            company=self.company_a,
            name="Session A",
            job_title="Backend Engineer",
            job_description="Build Django APIs",
            status="active",
        )
        self.session_b = Session.objects.create(
            company=self.company_b,
            name="Session B",
            job_title="Frontend Engineer",
            job_description="Build React UIs",
            status="active",
        )
        self.cand_a = Candidate.objects.create(
            session=self.session_a,
            name="Cand A",
            email=f"cand-a-{uuid.uuid4().hex[:6]}@example.com",
            raw_resume_data={"summary": "COMPANY_A_RESUME"},
        )
        self.cand_b = Candidate.objects.create(
            session=self.session_b,
            name="Cand B",
            email=f"cand-b-{uuid.uuid4().hex[:6]}@example.com",
            raw_resume_data={"summary": "SECRET_COMPANY_B_RESUME"},
        )
        self.round_iv_a = SessionRound.objects.create(
            session=self.session_a,
            round_type="interview",
            round_number=1,
            name="AI Interview",
            time_limit_minutes=30,
            proctoring_policy={"location_mode": "off"},
            interview_questions=[{"q": "Explain Python GIL", "expected_keywords": ["thread", "lock"]}],
        )
        self.round_mcq_a = SessionRound.objects.create(
            session=self.session_a,
            round_type="mcq",
            round_number=2,
            name="MCQ Round",
            time_limit_minutes=30,
            proctoring_policy={"location_mode": "off"},
        )
        self.problem = CodingProblem.objects.create(
            slug=f"hf-prob-{uuid.uuid4().hex[:6]}",
            title="Identity",
            difficulty="Easy",
            description="Return x",
            starter_code={"python": "def solve(x):\n    return x"},
            test_cases=[{"input": {"x": 1}, "expected_output": 1}],
        )

    def _dev_jwt(self):
        return jwt.encode(
            {"developer_id": str(self.dev.id), "exp": timezone.now() + timedelta(minutes=30)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

    def _admin_jwt(self):
        return jwt.encode(
            {"is_admin": True, "role": "super_admin", "email": "admin@between.example", "exp": timezone.now() + timedelta(minutes=30)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

    def _attempt(self, sr, status="in_progress", started_offset_min=5, submitted_at=None, candidate=None):
        cand = candidate or self.cand_a
        att, raw_tok, _ = issue_round_invitation(cand, sr)
        att.status = status
        att.started_at = timezone.now() - timedelta(minutes=started_offset_min)
        att.submitted_at = submitted_at
        att.save(update_fields=["status", "started_at", "submitted_at"])
        ProctoringConsent.objects.create(
            candidate=cand,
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
        return att, raw_tok

    # (a1) recommend_rounds requires API key + session ownership
    def test_a1_recommend_rounds_requires_auth_and_ownership(self):
        r_unauth = round_views.recommend_rounds(
            self.factory.post(f"/api/v1/sessions/{self.session_a.id}/recommend-rounds"),
            str(self.session_a.id),
        )
        self.assertEqual(r_unauth.status_code, 401)

        r_foreign = round_views.recommend_rounds(
            self.factory.post(
                f"/api/v1/sessions/{self.session_a.id}/recommend-rounds",
                HTTP_X_API_KEY=self.key_b.secret_key,
            ),
            str(self.session_a.id),
        )
        self.assertEqual(r_foreign.status_code, 403)

        r_bad_uuid = round_views.recommend_rounds(
            self.factory.post(
                "/api/v1/sessions/not-a-uuid/recommend-rounds",
                HTTP_X_API_KEY=self.key_a.secret_key,
            ),
            "not-a-uuid",
        )
        self.assertEqual(r_bad_uuid.status_code, 400)

        r_new_unauth = round_views.recommend_rounds(
            self.factory.post("/api/v1/sessions/new/recommend-rounds", data="{}", content_type="application/json"),
            "new",
        )
        self.assertEqual(r_new_unauth.status_code, 401)

    # (a2) upload_question_paper requires API key + session ownership
    def test_a2_upload_question_paper_requires_auth_and_ownership(self):
        f = SimpleUploadedFile("q.txt", b"Q1: 1+1?\nA) 1 B) 2", content_type="text/plain")
        r_unauth = round_views.upload_question_paper(
            self.factory.post("/api/v1/sessions/upload-question-paper", {"file": f, "session_id": str(self.session_a.id)})
        )
        self.assertEqual(r_unauth.status_code, 401)

        f2 = SimpleUploadedFile("q.txt", b"Q1: 1+1?\nA) 1 B) 2", content_type="text/plain")
        r_foreign = round_views.upload_question_paper(
            self.factory.post(
                "/api/v1/sessions/upload-question-paper",
                {"file": f2, "session_id": str(self.session_a.id)},
                HTTP_X_API_KEY=self.key_b.secret_key,
            )
        )
        self.assertEqual(r_foreign.status_code, 403)

    # (b) generate_interview_questions scopes candidate lookup to session
    def test_b_generate_interview_questions_scopes_candidate_to_session(self):
        fake_agent = MagicMock()
        fake_agent.generate_questions.return_value = [{"q": "Q1"}]
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent):
            resp = round_views.generate_interview_questions(
                self.factory.post(
                    f"/api/v1/sessions/{self.session_a.id}/rounds/{self.round_iv_a.id}/generate-questions",
                    data=json.dumps({"candidate_id": str(self.cand_b.id)}),
                    content_type="application/json",
                    HTTP_X_API_KEY=self.key_a.secret_key,
                ),
                str(self.session_a.id),
                str(self.round_iv_a.id),
            )
        self.assertEqual(resp.status_code, 200)
        passed_resume = fake_agent.generate_questions.call_args.kwargs.get("candidate_resume")
        self.assertNotEqual(passed_resume, {"summary": "SECRET_COMPANY_B_RESUME"})
        self.assertEqual(passed_resume, {})

    # (c) submit_interview_answer enforces lock/submitted/round_type/deadline & hides scores
    def test_c_submit_interview_answer_guards_and_hides_scores(self):
        fake_eval = {
            "relevance_score": 88,
            "depth_score": 77,
            "accuracy_score": 91,
            "keywords_hit": ["thread"],
            "keywords_missed": ["lock"],
            "feedback": "Good explanation.",
        }
        fake_agent = MagicMock()
        fake_agent.evaluate_answer.return_value = fake_eval

        att_ok, tok_ok = self._attempt(self.round_iv_a, status="in_progress", started_offset_min=5)
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent):
            r_ok = round_views.submit_interview_answer(
                self.factory.post(
                    "/api/v1/test/submit-interview-answer",
                    data=json.dumps({"question_index": 0, "answer_text": "GIL serializes bytecode."}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_ok}",
                )
            )
        self.assertEqual(r_ok.status_code, 200)
        body = json.loads(r_ok.content)["data"]
        for k in ("relevance_score", "depth_score", "accuracy_score", "keywords_hit", "keywords_missed"):
            self.assertNotIn(k, body)

        # Submitted attempt rejected (409)
        att_ok.status = "submitted"
        att_ok.submitted_at = timezone.now()
        att_ok.save()
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent):
            r_sub = round_views.submit_interview_answer(
                self.factory.post(
                    "/api/v1/test/submit-interview-answer",
                    data=json.dumps({"question_index": 0, "answer_text": "tamper"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_ok}",
                )
            )
        self.assertEqual(r_sub.status_code, 409)

        # Wrong round_type rejected (403)
        _att_m, tok_m = self._attempt(self.round_mcq_a, status="in_progress", started_offset_min=5)
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent):
            r_wrong = round_views.submit_interview_answer(
                self.factory.post(
                    "/api/v1/test/submit-interview-answer",
                    data=json.dumps({"question_index": 0, "answer_text": "wrong round"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_m}",
                )
            )
        self.assertEqual(r_wrong.status_code, 403)

        # Expired started_at + time_limit_minutes rejected (403)
        cand_exp = Candidate.objects.create(
            session=self.session_a,
            name="Cand Exp",
            email=f"cand-exp-{uuid.uuid4().hex[:6]}@example.com",
            raw_resume_data={},
        )
        _att_exp, tok_exp = self._attempt(self.round_iv_a, status="in_progress", started_offset_min=35, candidate=cand_exp)
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent):
            r_exp = round_views.submit_interview_answer(
                self.factory.post(
                    "/api/v1/test/submit-interview-answer",
                    data=json.dumps({"question_index": 0, "answer_text": "late"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_exp}",
                )
            )
        self.assertEqual(r_exp.status_code, 403)

    # (d) OTP "Matched" substring bypass removed & logs/errors sanitized
    def test_d_otp_matched_check_and_sanitization(self):
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"Status": "Error", "Details": "OTP Previously Matched - Invalid"}
        with patch.dict(os.environ, {"TWOFACTOR_API_KEY": "fake-key-for-test"}):
            with patch("api.services.twofactor_service.httpx.get", return_value=fake_resp):
                res = twofactor_service.verify_otp("sess-secret-id", "123456")
        self.assertFalse(res["success"])
        self.assertNotIn("Matched", str(res.get("error") or ""))
        self.assertEqual(res["error"], "Invalid verification code")

        # Simulated demo OTP fallback disabled on provider failure
        fail_resp = MagicMock()
        fail_resp.status_code = 500
        fail_resp.text = "Internal Secret Failure"
        with patch.dict(os.environ, {"TWOFACTOR_API_KEY": "fake-key-for-test"}):
            with patch("api.services.twofactor_service.httpx.get", return_value=fail_resp):
                r_otp = verification.send_phone_otp(
                    self.factory.post(
                        "/api/v1/auth/verification/send-phone-otp",
                        data=json.dumps({"phone": "+919876543210", "role": "seeker", "email": "s@example.com"}),
                        content_type="application/json",
                    )
                )
        self.assertEqual(r_otp.status_code, 503)
        self.assertNotIn("Simulated OTP", r_otp.content.decode("utf-8"))

    # (e) Developer password reset uses DeveloperAccount; recruiter stays Company
    def test_e_developer_reset_uses_developer_account_and_recruiter_stays_company(self):
        # Developer forgot/reset targets DeveloperAccount only (distinct IPs to respect 3/hr IP limit)
        with patch("api.views.password_reset.send_email", return_value=True) as mock_send:
            r_df = pw_views.forgot_password_developer(
                self.factory.post(
                    "/api/developer/auth/forgot-password",
                    data=json.dumps({"email": self.dev.email}),
                    content_type="application/json",
                    REMOTE_ADDR="10.0.0.1",
                )
            )
            self.assertEqual(r_df.status_code, 200)
            self.assertEqual(mock_send.call_count, 1)

        dev_tok = pw_views._make_reset_token(self.dev.id, "developer")
        r_dr = pw_views.reset_password_developer(
            self.factory.post(
                "/api/developer/auth/reset-password",
                data=json.dumps({"token": dev_tok, "new_password": "DevNewPassword1!"}),
                content_type="application/json",
                REMOTE_ADDR="10.0.0.2",
            )
        )
        self.assertEqual(r_dr.status_code, 200)
        self.dev.refresh_from_db()
        self.assertTrue(pw_views.pwd_context.verify("DevNewPassword1!", self.dev.password_hash))

        # Forged developer token pointing to Company.id MUST NOT reset Company
        forged_comp_tok = pw_views._make_reset_token(self.company_a.id, "developer")
        r_cross = pw_views.reset_password_developer(
            self.factory.post(
                "/api/developer/auth/reset-password",
                data=json.dumps({"token": forged_comp_tok, "new_password": "HijackPassword1!"}),
                content_type="application/json",
                REMOTE_ADDR="10.0.0.3",
            )
        )
        self.assertEqual(r_cross.status_code, 404)
        self.company_a.refresh_from_db()
        self.assertTrue(pw_views.pwd_context.verify("RecA1234!", self.company_a.password_hash))

        # Recruiter reset still updates Company
        rec_tok = pw_views._make_reset_token(self.company_a.id, "recruiter")
        r_rr = pw_views.reset_password_recruiter(
            self.factory.post(
                "/api/v1/auth/reset-password",
                data=json.dumps({"token": rec_tok, "new_password": "RecNewPassword1!"}),
                content_type="application/json",
                REMOTE_ADDR="10.0.0.4",
            )
        )
        self.assertEqual(r_rr.status_code, 200)
        self.company_a.refresh_from_db()
        self.assertTrue(pw_views.pwd_context.verify("RecNewPassword1!", self.company_a.password_hash))

    # (f) Webhook & LinkedIn SSRF guard
    def test_f_webhook_and_linkedin_ssrf_guard(self):
        r_create = dev_webhooks.webhooks_root(
            self.factory.post(
                "/api/developer/webhooks",
                data=json.dumps({"url": "http://169.254.169.254/latest/meta-data/", "events": ["resume.parsed"]}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt()}",
            )
        )
        self.assertEqual(r_create.status_code, 400)

        wh = Webhook.objects.create(
            developer=self.dev,
            url="https://127.0.0.1/internal",
            events=["resume.parsed"],
            secret="whsec_dummy",
            is_active=True,
        )
        r_test = dev_webhooks.test_webhook(
            self.factory.post(f"/api/developer/webhooks/{wh.id}/test", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt()}"),
            str(wh.id),
        )
        self.assertEqual(r_test.status_code, 200)
        data = json.loads(r_test.content)["data"]
        self.assertFalse(data["delivered"])
        self.assertNotIn("response_body", data)

        # LinkedIn scraper blocks non-LinkedIn / metadata URL without making HTTP request
        fake_llm = MagicMock()
        fake_llm.generate.return_value = '{"job_title":"Eng","company_name":"X","location":"R","job_description":"D"}'
        with patch.object(linkedin_scraper, "RotateLLMClient", return_value=fake_llm), \
             patch("socket.create_connection") as mock_sock:
            res = linkedin_scraper.fetch_linkedin_job_details("http://169.254.169.254/latest/meta-data/")
        self.assertFalse(res["scraped_successfully"])
        mock_sock.assert_not_called()

    # (g) debug_project_relevance requires admin JWT even when DEBUG=True
    def test_g_debug_project_relevance_admin_guard(self):
        with override_settings(DEBUG=False):
            r_off = seeker_resume_builder.debug_project_relevance(
                self.factory.post("/api/debug/project-relevance", data="{}", content_type="application/json")
            )
            self.assertEqual(r_off.status_code, 404)

        with override_settings(DEBUG=True):
            r_unauth = seeker_resume_builder.debug_project_relevance(
                self.factory.post("/api/debug/project-relevance", data="{}", content_type="application/json")
            )
            self.assertEqual(r_unauth.status_code, 401)

            r_ok = seeker_resume_builder.debug_project_relevance(
                self.factory.post(
                    "/api/debug/project-relevance",
                    data=json.dumps({"resume": {"projects": []}, "job_description": "python"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}",
                )
            )
            self.assertEqual(r_ok.status_code, 200)

    # (h) Code execution (external + local) disabled by default
    def test_h_code_execution_disabled_by_default(self):
        with patch.object(piston_sandbox.requests, "post") as mock_post, \
             patch("subprocess.run") as mock_sub:
            with self.assertRaises(piston_sandbox.SandboxUnavailableError):
                piston_sandbox.execute_in_piston(
                    code="def solve(x): return x",
                    language="python",
                    test_cases=[{"input": {"x": 1}, "expected_output": 1}],
                    func_name="solve",
                )
            mock_post.assert_not_called()
            mock_sub.assert_not_called()

        # Coding attempt run_code returns 503 with zero outbound calls
        round_coding = SessionRound.objects.create(
            session=self.session_a,
            round_type="coding",
            round_number=3,
            name="Coding Round",
            time_limit_minutes=30,
            proctoring_policy={"location_mode": "off"},
            coding_problems=[{"slug": self.problem.slug}],
        )
        _att_c, tok_c = self._attempt(round_coding, status="in_progress", started_offset_min=5)
        with patch.object(piston_sandbox.requests, "post") as mock_post, \
             patch("subprocess.run") as mock_sub:
            r_run = round_views.run_code(
                self.factory.post(
                    "/api/v1/test/run-code",
                    data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": self.problem.slug}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_c}",
                )
            )
        self.assertEqual(r_run.status_code, 503)
        mock_post.assert_not_called()
        mock_sub.assert_not_called()

        # Reconciled stricter ordering: unknown slug rejected 403 and wrong round_type rejected 403 before 503
        r_unknown = round_views.run_code(
            self.factory.post(
                "/api/v1/test/run-code",
                data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": "nonexistent"}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {tok_c}",
            )
        )
        self.assertEqual(r_unknown.status_code, 403)

        _att_m, tok_m = self._attempt(self.round_mcq_a, status="in_progress", started_offset_min=5)
        r_wrong_round = round_views.run_code(
            self.factory.post(
                "/api/v1/test/run-code",
                data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": self.problem.slug}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {tok_m}",
            )
        )
        self.assertEqual(r_wrong_round.status_code, 403)
