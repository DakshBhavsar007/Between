"""Phase 3D Wave 2 integration regression tests for coordinator-applied security fixes."""

import json
import unittest
import uuid
from datetime import timedelta
from io import BytesIO
from unittest.mock import MagicMock, patch

import jwt
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import JsonResponse
from django.test import RequestFactory
from django.utils import timezone

from api.decorators import require_developer_jwt
from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    DeveloperAccount,
    JobApplication,
    JobSeekerAccount,
    ProctoringConsent,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.views import proctoring as proctoring_views
from api.views import round_views


class Phase3DWave2IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.comp_a = Company.objects.create(
            name="Alpha Corp",
            email=f"alpha-{uuid.uuid4().hex[:8]}@example.com",
            password_hash="hash-a",
        )
        self.comp_b = Company.objects.create(
            name="Beta Corp",
            email=f"beta-{uuid.uuid4().hex[:8]}@example.com",
            password_hash="hash-b",
        )
        self.key_a = APIKey.objects.create(
            company=self.comp_a,
            key_name="alpha-key",
            secret_key=f"sk_test_{uuid.uuid4().hex}",
            public_key=f"pk_test_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.key_b = APIKey.objects.create(
            company=self.comp_b,
            key_name="beta-key",
            secret_key=f"sk_test_{uuid.uuid4().hex}",
            public_key=f"pk_test_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.sess_a = Session.objects.create(
            company=self.comp_a,
            name="Alpha Hiring",
            job_title="Backend Engineer",
            job_description="Build secure APIs",
            status="active",
        )
        self.sess_b = Session.objects.create(
            company=self.comp_b,
            name="Beta Hiring",
            job_title="Frontend Engineer",
            job_description="Build UIs",
            status="active",
        )
        self.round_iv = SessionRound.objects.create(
            session=self.sess_a,
            round_number=1,
            name="AI Interview",
            round_type="interview",
            proctoring_policy={"location_mode": "off"},
            interview_questions=[{"q": "Explain ACID.", "expected_keywords": ["atomicity", "isolation"]}],
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.sess_a,
            round_number=2,
            name="MCQ Round",
            round_type="mcq",
            proctoring_policy={"location_mode": "off"},
        )
        self.cand_a = Candidate.objects.create(
            session=self.sess_a,
            name="Alice",
            email=f"alice-{uuid.uuid4().hex[:6]}@example.com",
            raw_resume_data={"summary": "ALPHA_SECRET_RESUME"},
        )
        self.cand_b = Candidate.objects.create(
            session=self.sess_b,
            name="Bob",
            email=f"bob-{uuid.uuid4().hex[:6]}@example.com",
            raw_resume_data={"summary": "BETA_SECRET_RESUME"},
        )

    def _grant_consent(self, attempt):
        ProctoringConsent.objects.create(
            candidate=attempt.candidate,
            attempt=attempt,
            policy_version="v1",
            location_mode="off",
            location_purpose="Not required",
            consent_camera=True,
            consent_microphone=True,
            consent_location=False,
            consent_recording=True,
            accepted_at=timezone.now(),
        )

    def test_recommend_rounds_requires_api_key_and_ownership(self):
        req_unauth = self.factory.post(
            f"/api/v1/sessions/{self.sess_a.id}/recommend-rounds",
            data=json.dumps({}),
            content_type="application/json",
        )
        self.assertEqual(round_views.recommend_rounds(req_unauth, str(self.sess_a.id)).status_code, 401)

        req_cross = self.factory.post(
            f"/api/v1/sessions/{self.sess_a.id}/recommend-rounds",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=self.key_b.secret_key,
        )
        self.assertEqual(round_views.recommend_rounds(req_cross, str(self.sess_a.id)).status_code, 403)

        req_bad_id = self.factory.post(
            "/api/v1/sessions/not-a-uuid/recommend-rounds",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_API_KEY=self.key_a.secret_key,
        )
        self.assertEqual(round_views.recommend_rounds(req_bad_id, "not-a-uuid").status_code, 400)

        with patch("api.views.round_views.RoundRecommendationAgent") as mock_agent_cls:
            mock_agent_cls.return_value.recommend.return_value = {"rounds": []}
            req_ok = self.factory.post(
                f"/api/v1/sessions/{self.sess_a.id}/recommend-rounds",
                data=json.dumps({}),
                content_type="application/json",
                HTTP_X_API_KEY=self.key_a.secret_key,
            )
            self.assertEqual(round_views.recommend_rounds(req_ok, str(self.sess_a.id)).status_code, 200)

    def test_upload_question_paper_requires_api_key_and_ownership_and_sanitizes_valueerror(self):
        pdf = SimpleUploadedFile("paper.txt", b"Q1. What is Python?", content_type="text/plain")
        req_unauth = self.factory.post("/api/v1/sessions/upload-question-paper", {"file": pdf})
        self.assertEqual(round_views.upload_question_paper(req_unauth).status_code, 401)

        pdf2 = SimpleUploadedFile("paper.txt", b"Q1. What is Python?", content_type="text/plain")
        req_cross = self.factory.post(
            "/api/v1/sessions/upload-question-paper",
            {"file": pdf2, "session_id": str(self.sess_a.id)},
            HTTP_X_API_KEY=self.key_b.secret_key,
        )
        self.assertEqual(round_views.upload_question_paper(req_cross).status_code, 403)

        pdf3 = SimpleUploadedFile("paper.txt", b"bad", content_type="text/plain")
        with patch("agents.mcq_paper_parser_agent.MCQPaperParserAgent") as mock_parser_cls:
            mock_parser_cls.return_value.extract_and_parse.side_effect = ValueError("INTERNAL_PARSER_SECRET")
            req_err = self.factory.post(
                "/api/v1/sessions/upload-question-paper",
                {"file": pdf3, "session_id": str(self.sess_a.id)},
                HTTP_X_API_KEY=self.key_a.secret_key,
            )
            resp = round_views.upload_question_paper(req_err)
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("INTERNAL_PARSER_SECRET", resp.content.decode("utf-8"))

    def test_generate_interview_questions_scopes_candidate_to_session(self):
        with patch("api.views.round_views.InterviewAgent") as mock_agent_cls:
            mock_agent_cls.return_value.generate_questions.return_value = [{"q": "Hi"}]
            req = self.factory.post(
                f"/api/v1/sessions/{self.sess_a.id}/rounds/{self.round_iv.id}/generate-questions",
                data=json.dumps({"candidate_id": str(self.cand_b.id)}),
                content_type="application/json",
                HTTP_X_API_KEY=self.key_a.secret_key,
            )
            resp = round_views.generate_interview_questions(req, str(self.sess_a.id), str(self.round_iv.id))
        self.assertEqual(resp.status_code, 200)
        passed_resume = mock_agent_cls.return_value.generate_questions.call_args.kwargs["candidate_resume"]
        self.assertEqual(passed_resume, {})

        req_bad = self.factory.post(
            f"/api/v1/sessions/{self.sess_a.id}/rounds/{self.round_iv.id}/generate-questions",
            data=json.dumps({"candidate_id": "invalid-uuid"}),
            content_type="application/json",
            HTTP_X_API_KEY=self.key_a.secret_key,
        )
        self.assertEqual(round_views.generate_interview_questions(req_bad, str(self.sess_a.id), str(self.round_iv.id)).status_code, 400)

    def test_submit_interview_answer_enforces_round_type_lock_and_redacts_eval(self):
        att_iv, raw_iv, _ = issue_round_invitation(self.cand_a, self.round_iv)
        self._grant_consent(att_iv)
        att_mcq, raw_mcq, _ = issue_round_invitation(self.cand_a, self.round_mcq)
        self._grant_consent(att_mcq)

        # Wrong round type -> 403
        req_wrong = self.factory.post(
            "/api/v1/test/submit-interview-answer",
            data=json.dumps({"question_index": 0, "answer_text": "hello"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw_mcq}",
        )
        self.assertEqual(round_views.submit_interview_answer(req_wrong).status_code, 403)

        # Valid open interview -> 200, internal eval stored in DB, redacted from response
        with patch("api.views.round_views.InterviewAgent") as mock_agent_cls:
            mock_agent_cls.return_value.evaluate_answer.return_value = {
                "relevance_score": 92,
                "depth_score": 88,
                "accuracy_score": 95,
                "keywords_hit": ["atomicity"],
                "keywords_missed": ["isolation"],
                "feedback": "INTERNAL_LLM_SCORE_FEEDBACK",
            }
            req_ok = self.factory.post(
                "/api/v1/test/submit-interview-answer",
                data=json.dumps({"question_index": 0, "answer_text": "ACID ensures atomicity"}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {raw_iv}",
            )
            resp_ok = round_views.submit_interview_answer(req_ok)
        self.assertEqual(resp_ok.status_code, 200)
        body_ok = json.loads(resp_ok.content)["data"]
        self.assertTrue(body_ok["accepted"])
        self.assertNotIn("relevance_score", body_ok)
        self.assertNotIn("keywords_hit", body_ok)
        self.assertNotIn("INTERNAL_LLM_SCORE_FEEDBACK", resp_ok.content.decode("utf-8"))
        att_iv.refresh_from_db()
        self.assertEqual(att_iv.interview_transcript[0]["relevance_score"], 92)

        # Locked/submitted -> 409
        att_iv.status = "submitted"
        att_iv.locked_at = timezone.now()
        att_iv.save(update_fields=["status", "locked_at"])
        req_locked = self.factory.post(
            "/api/v1/test/submit-interview-answer",
            data=json.dumps({"question_index": 0, "answer_text": "tampered"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw_iv}",
        )
        self.assertEqual(round_views.submit_interview_answer(req_locked).status_code, 409)

    def test_proctoring_endpoints_and_flag_reject_locked_attempts_and_bad_screenshot(self):
        att, raw, _ = issue_round_invitation(self.cand_a, self.round_iv)
        # Bad screenshot -> 400
        req_bad_ss = self.factory.post(
            "/api/v1/test/proctoring-flag",
            data=json.dumps({"type": "tab_switch", "screenshot_base64": "javascript:alert(1)"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        self.assertEqual(round_views.save_proctoring_flag(req_bad_ss).status_code, 400)

        # Lock attempt
        att.status = "submitted"
        att.locked_at = timezone.now()
        att.save(update_fields=["status", "locked_at"])

        req_flag = self.factory.post(
            "/api/v1/test/proctoring-flag",
            data=json.dumps({"type": "tab_switch"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        self.assertEqual(round_views.save_proctoring_flag(req_flag).status_code, 409)

        req_consent = self.factory.post(
            "/api/v1/test/proctoring/consent",
            data=json.dumps({"consent_camera": True}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        self.assertEqual(proctoring_views.record_proctoring_consent(req_consent).status_code, 409)

        req_loc = self.factory.post(
            "/api/v1/test/proctoring/location",
            data=json.dumps({"latitude": 12.9, "longitude": 77.6, "accuracy": 20}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        self.assertEqual(proctoring_views.submit_proctoring_location(req_loc).status_code, 409)

    def test_validate_test_token_rejects_deleted_candidate_and_scopes_application(self):
        att, raw, _ = issue_round_invitation(self.cand_a, self.round_iv)
        seeker = JobSeekerAccount.objects.create(
            email=f"seeker-{uuid.uuid4().hex[:6]}@example.com",
            full_name="Alice Seeker",
            password_hash="x",
        )
        JobApplication.objects.create(seeker=seeker, session=self.sess_b, candidate=self.cand_a, status="applied")
        req = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": raw}),
            content_type="application/json",
        )
        resp = round_views.validate_test_token(req)
        self.assertEqual(resp.status_code, 200)
        # Foreign-session JobApplication must not be returned
        self.assertIsNone(json.loads(resp.content)["data"]["application_id"])

        self.cand_a.deleted_at = timezone.now()
        self.cand_a.save(update_fields=["deleted_at"])
        req_del = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": raw}),
            content_type="application/json",
        )
        self.assertEqual(round_views.validate_test_token(req_del).status_code, 401)

    def test_require_developer_jwt_sanitizes_401_and_logging_suppresses_httpx_info(self):
        @require_developer_jwt
        def dummy_view(request):
            return JsonResponse({"ok": True})

        req = self.factory.get("/api/developer/dummy", HTTP_AUTHORIZATION="Bearer not-a-real-jwt")
        with patch("api.decorators.jwt.decode", side_effect=RuntimeError("SECRET_JWT_INTERNAL")):
            resp = dummy_view(req)
        self.assertEqual(resp.status_code, 401)
        body = resp.content.decode("utf-8")
        self.assertNotIn("SECRET_JWT_INTERNAL", body)
        self.assertIn("Invalid or expired token", body)

        loggers = getattr(settings, "LOGGING", {}).get("loggers", {})
        self.assertEqual(loggers.get("httpx", {}).get("level"), "WARNING")
        self.assertEqual(loggers.get("httpcore", {}).get("level"), "WARNING")
