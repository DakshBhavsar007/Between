"""
Phase 1 Security Remediation Regression Tests
─────────────────────────────────────────────
Runs strictly against an isolated in-memory SQLite DB with mocked external
agents (zero Neon DB contact, zero real emails, zero R2 calls).
"""

from datetime import timedelta
import json
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.contrib import admin as django_admin
from django.test import RequestFactory
from django.utils import timezone

from api.models import (
    ApplicantRoundAttempt,
    Candidate,
    Company,
    MCQQuestion,
    ProctoringConsent,
    ProctoringRecording,
    Session,
    SessionRound,
)

# Stub agents.interview_agent on import if local env pairs openai==1.30.1 with httpx>=0.28.
# Avoid patch.dict(sys.modules, ...) so transitive PyO3/cryptography imports stay cached.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import proctoring, round_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase1SecurityRemediationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

        self.company = Company.objects.create(
            name="Between",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Intern Drive",
            job_title="Full Stack Developer Intern",
            job_description="JD",
        )
        self.mcq_round = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude",
        )
        self.coding_round = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding",
        )
        self.interview_round = SessionRound.objects.create(
            session=self.session,
            round_type="interview",
            round_number=3,
            name="AI Interview",
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Priya Sharma",
            email="priya@example.com",
        )
        self.other_candidate = Candidate.objects.create(
            session=self.session,
            name="Other Candidate",
            email="other@example.com",
        )
        self.mcq_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.mcq_round,
            access_token="tok-mcq-real",
            token_hash=__import__("api.services.assessment_invitation_service", fromlist=["hash_invitation_token"]).hash_invitation_token("tok-mcq-real"),
            token_expires_at=timezone.now() + timedelta(days=3),
            status="pending",
        )
        self.coding_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.coding_round,
            access_token="tok-coding-real",
            token_hash=__import__("api.services.assessment_invitation_service", fromlist=["hash_invitation_token"]).hash_invitation_token("tok-coding-real"),
            token_expires_at=timezone.now() + timedelta(days=3),
            status="pending",
        )
        self.interview_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.interview_round,
            access_token="tok-interview-real",
            token_hash=__import__("api.services.assessment_invitation_service", fromlist=["hash_invitation_token"]).hash_invitation_token("tok-interview-real"),
            token_expires_at=timezone.now() + timedelta(days=3),
            status="pending",
        )

    def tearDown(self):
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _post_with_token(self, path, token, payload=None, extra_qs=""):
        url = f"{path}?token={token}{extra_qs}"
        return self.factory.post(
            url,
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def _get_with_token(self, path, token, extra_qs=""):
        url = f"{path}?token={token}{extra_qs}"
        return self.factory.get(url, HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_mock_test_url_param_cannot_bypass_validate_or_prerequisites(self):
        req = self._post_with_token(
            "/api/v1/test/validate-token",
            self.mcq_attempt.access_token,
            {"token": self.mcq_attempt.access_token, "is_mock_test": True},
            extra_qs="&is_mock_test=true",
        )
        resp = round_views.validate_test_token(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)["data"]
        self.assertFalse(data["is_mock_test"])
        self.assertEqual(data["location_mode"], "required_gps")
        self.assertFalse(data["prerequisites_satisfied"])
        self.assertIn("location_verification", data["missing_requirements"])

        mcq_req = self._get_with_token(
            "/api/v1/test/mcq-questions",
            self.mcq_attempt.access_token,
            extra_qs="&is_mock_test=true",
        )
        mcq_resp = round_views.get_mcq_questions(mcq_req)
        self.assertEqual(mcq_resp.status_code, 403)
        self.assertEqual(json.loads(mcq_resp.content)["data"]["code"], "proctoring_requirements_incomplete")

    def test_all_recruitment_assessment_apis_enforce_prerequisites(self):
        checks = [
            (round_views.get_mcq_questions, self._get_with_token("/api/v1/test/mcq-questions", self.mcq_attempt.access_token)),
            (round_views.submit_mcq, self._post_with_token("/api/v1/test/submit-mcq", self.mcq_attempt.access_token, {"answers": {}})),
            (round_views.get_coding_problems, self._get_with_token("/api/v1/test/coding-problems", self.coding_attempt.access_token)),
            (round_views.run_code, self._post_with_token("/api/v1/test/run-code", self.coding_attempt.access_token, {"code": "print(1)", "slug": "x"})),
            (round_views.submit_coding, self._post_with_token("/api/v1/test/submit-coding", self.coding_attempt.access_token, {"submissions": []})),
            (round_views.get_interview_questions, self._get_with_token("/api/v1/test/interview-questions", self.interview_attempt.access_token)),
            (round_views.submit_interview_answer, self._post_with_token("/api/v1/test/submit-interview-answer", self.interview_attempt.access_token, {"question_index": 0, "answer_text": "hi"})),
            (round_views.finalize_interview, self._post_with_token("/api/v1/test/finalize-interview", self.interview_attempt.access_token, {})),
            (round_views.transcribe_audio, self._post_with_token("/api/v1/test/transcribe-audio", self.interview_attempt.access_token, {})),
            (round_views.mock_submit, self._post_with_token("/api/v1/test/mock-submit", self.mcq_attempt.access_token, {"score": 99})),
        ]
        for view_fn, req in checks:
            resp = view_fn(req)
            self.assertEqual(resp.status_code, 403, f"{view_fn.__name__} did not return 403")
            body = json.loads(resp.content)
            self.assertEqual(body["data"]["code"], "proctoring_requirements_incomplete")
            self.assertFalse(body["data"]["is_mock_test"])

    def test_location_rejected_before_consent_persisted_and_ignores_spoofed_ids(self):
        now_ms = int(timezone.now().timestamp() * 1000)
        loc_req = self._post_with_token(
            "/api/v1/test/proctoring/location",
            self.mcq_attempt.access_token,
            {
                "latitude": 23.0225,
                "longitude": 72.5714,
                "accuracy": 35.0,
                "captured_at": now_ms,
                "candidate_id": str(self.other_candidate.id),
                "attempt_id": str(self.coding_attempt.id),
                "is_mock_test": True,
            },
        )
        loc_resp = proctoring.submit_proctoring_location(loc_req)
        self.assertEqual(loc_resp.status_code, 403)
        self.assertEqual(json.loads(loc_resp.content)["data"]["code"], "location_consent_required")
        self.assertEqual(ProctoringRecording.objects.count(), 0)

        # Record explicit consent — must ignore spoofed candidate_id / attempt_id.
        consent_req = self._post_with_token(
            "/api/v1/test/proctoring/consent",
            self.mcq_attempt.access_token,
            {
                "consent_camera": True,
                "consent_microphone": True,
                "consent_location": True,
                "candidate_id": str(self.other_candidate.id),
                "attempt_id": str(self.coding_attempt.id),
                "is_mock_test": True,
            },
        )
        consent_resp = proctoring.record_proctoring_consent(consent_req)
        self.assertEqual(consent_resp.status_code, 201)
        saved_consent = ProctoringConsent.objects.get()
        self.assertEqual(saved_consent.attempt_id, self.mcq_attempt.id)
        self.assertEqual(saved_consent.candidate_id, self.candidate.id)
        self.assertEqual(saved_consent.location_mode, "required_gps")
        self.assertTrue(saved_consent.location_purpose)
        self.assertEqual(saved_consent.policy_snapshot["retention_days"], 30)

    def test_invalid_stale_and_inaccurate_locations_are_rejected(self):
        c_req = self._post_with_token(
            "/api/v1/test/proctoring/consent",
            self.mcq_attempt.access_token,
            {"consent_camera": True, "consent_microphone": True, "consent_location": True},
        )
        self.assertEqual(proctoring.record_proctoring_consent(c_req).status_code, 201)

        now_ms = int(timezone.now().timestamp() * 1000)
        bad_payloads = [
            {"latitude": 999, "longitude": 72.5, "accuracy": 20, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": -200, "accuracy": 20, "captured_at": now_ms},
            {"latitude": 0.0, "longitude": 0.0, "accuracy": 20, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 0, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": -5, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": None, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 12000, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 25, "captured_at": now_ms - 300_000},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 25, "captured_at": now_ms + 300_000},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 25},
        ]
        for bad in bad_payloads:
            resp = proctoring.submit_proctoring_location(
                self._post_with_token("/api/v1/test/proctoring/location", self.mcq_attempt.access_token, bad)
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad}")

    def test_valid_consent_and_gps_unlocks_assessment_and_persists_across_refresh(self):
        q = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2 + 2 = ?",
            options={"A": "3", "B": "4"},
            correct_option="B",
        )
        # Pre-seed served question IDs so SQLite avoids Postgres-only JSONField __contains lookup.
        self.mcq_attempt.mcq_questions_served = [str(q.id)]
        self.mcq_attempt.save(update_fields=["mcq_questions_served"])
        now_ms = int(timezone.now().timestamp() * 1000)
        # Step 1: Media consent
        r1 = proctoring.record_proctoring_consent(
            self._post_with_token(
                "/api/v1/test/proctoring/consent",
                self.mcq_attempt.access_token,
                {"consent_camera": True, "consent_microphone": True},
            )
        )
        self.assertEqual(r1.status_code, 201)
        self.assertFalse(json.loads(r1.content)["data"]["prerequisites_satisfied"])

        # Step 2: Location consent (preserves prior media consent!)
        r2 = proctoring.record_proctoring_consent(
            self._post_with_token(
                "/api/v1/test/proctoring/consent",
                self.mcq_attempt.access_token,
                {"consent_location": True},
            )
        )
        self.assertEqual(r2.status_code, 201)
        d2 = json.loads(r2.content)["data"]
        self.assertTrue(d2["media_consent_recorded"])
        self.assertTrue(d2["location_consent_recorded"])
        self.assertFalse(d2["location_verified"])

        # Step 3: Valid fresh location
        r3 = proctoring.submit_proctoring_location(
            self._post_with_token(
                "/api/v1/test/proctoring/location",
                self.mcq_attempt.access_token,
                {"latitude": 23.022567, "longitude": 72.571389, "accuracy": 42.3, "captured_at": now_ms},
            )
        )
        self.assertEqual(r3.status_code, 200)
        d3 = json.loads(r3.content)["data"]
        self.assertTrue(d3["prerequisites_satisfied"])

        rec = ProctoringRecording.objects.get(attempt=self.mcq_attempt)
        self.assertEqual(rec.initial_lat, 23.023)
        self.assertEqual(rec.initial_lng, 72.571)
        self.assertEqual(rec.initial_accuracy_m, 42.3)
        self.assertEqual(rec.location_history, [])
        self.assertIsNotNone(rec.retention_expires_at)

        # Simulate refresh / reopen -> server state still satisfies prerequisites
        val_resp = round_views.validate_test_token(
            self._post_with_token("/api/v1/test/validate-token", self.mcq_attempt.access_token, {"token": self.mcq_attempt.access_token})
        )
        val_data = json.loads(val_resp.content)["data"]
        self.assertTrue(val_data["prerequisites_satisfied"])
        self.assertTrue(val_data["location_verified"])

        # Now real MCQ endpoint succeeds!
        q_resp = round_views.get_mcq_questions(
            self._get_with_token("/api/v1/test/mcq-questions", self.mcq_attempt.access_token)
        )
        self.assertEqual(q_resp.status_code, 200)
        self.assertEqual(len(json.loads(q_resp.content)["data"]), 1)

        # Other candidate's coding attempt remains locked!
        coding_resp = round_views.get_coding_problems(
            self._get_with_token("/api/v1/test/coding-problems", self.coding_attempt.access_token)
        )
        self.assertEqual(coding_resp.status_code, 403)

    def test_authorized_waiver_allows_entry_but_unauthorized_waiver_denied(self):
        q = MCQQuestion.objects.create(
            category="aptitude",
            question_text="1 + 1 = ?",
            options={"A": "1", "B": "2"},
            correct_option="B",
        )
        self.mcq_attempt.mcq_questions_served = [str(q.id)]
        self.mcq_attempt.save(update_fields=["mcq_questions_served"])

        # Media consent granted
        proctoring.record_proctoring_consent(
            self._post_with_token(
                "/api/v1/test/proctoring/consent",
                self.mcq_attempt.access_token,
                {"consent_camera": True, "consent_microphone": True},
            )
        )
        # Unauthorized role waiver MUST NOT bypass GPS
        self.candidate.accommodations = {
            "waive_location": True,
            "waive_location_authorized_by": "someone@between.com",
            "waive_location_authorized_role": "reviewer",
        }
        self.candidate.save()
        resp_denied = round_views.get_mcq_questions(
            self._get_with_token("/api/v1/test/mcq-questions", self.mcq_attempt.access_token)
        )
        self.assertEqual(resp_denied.status_code, 403)

        # Authorized hiring_manager waiver allows entry
        self.candidate.accommodations["waive_location_authorized_role"] = "hiring_manager"
        self.candidate.save()
        resp_ok = round_views.get_mcq_questions(
            self._get_with_token("/api/v1/test/mcq-questions", self.mcq_attempt.access_token)
        )
        self.assertEqual(resp_ok.status_code, 200)

    def test_admin_recording_access_restricted_and_hides_coords_in_list(self):
        rec_admin = django_admin.site._registry[ProctoringRecording]
        for forbidden in ("initial_lat", "initial_lng", "latest_lat", "latest_lng", "location_history"):
            self.assertNotIn(forbidden, rec_admin.list_display)
            self.assertNotIn(forbidden, rec_admin.search_fields)

        staff_req = self.factory.get("/admin/api/proctoringrecording/")
        staff_req.user = MagicMock(is_active=True, is_staff=True, is_superuser=False)
        self.assertFalse(rec_admin.has_module_permission(staff_req))
        self.assertFalse(rec_admin.has_view_permission(staff_req))
        self.assertFalse(rec_admin.has_change_permission(staff_req))
        self.assertFalse(rec_admin.has_add_permission(staff_req))

        super_req = self.factory.get("/admin/api/proctoringrecording/")
        super_req.user = MagicMock(is_active=True, is_staff=True, is_superuser=True)
        self.assertTrue(rec_admin.has_view_permission(super_req))
        self.assertFalse(rec_admin.has_change_permission(super_req))
        self.assertFalse(rec_admin.has_add_permission(super_req))

        consent_admin = django_admin.site._registry[ProctoringConsent]
        self.assertFalse(consent_admin.has_view_permission(staff_req))
        self.assertTrue(consent_admin.has_view_permission(super_req))
        self.assertFalse(consent_admin.has_change_permission(super_req))

    def test_seeker_mock_tests_remain_separate_from_recruitment_guard(self):
        # Confirm seeker mock endpoints still live on their own separate auth/model path.
        self.assertTrue(callable(round_views.create_mock_attempt))
        self.assertTrue(callable(round_views.seeker_mock_run_code))
        self.assertFalse(hasattr(round_views.create_mock_attempt, "__wrapped__"))
