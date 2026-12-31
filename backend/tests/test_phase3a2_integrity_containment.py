"""
Phase 3A.2 — Final Assessment Integrity & Destructive Operation Containment Tests
─────────────────────────────────────────────────────────────────────────────────
Covers:
A. mock_submit() never trusts client scores/recommendations, derives MCQ score
   server-side when served questions + answers exist, leaves coding/interview
   unverified with score=None, enforces transactional row lock + idempotency.
   submit_mock_attempt() locks SeekerMockAttempt (409 on resubmit) and never
   trusts client all_passed on coding practice attempts.
B. Unreleased MCQ results are hidden from candidate-facing endpoints
   (submit_mcq fresh/replay, mock_submit fresh/replay, my_applications with
   missing or future result_announcement_date, and rejection_reason), while
   authorized recruiters still see scores in get_applicant_results().
   Scores appear to candidates ONLY when result_announcement_date <= now OR
   attempt.status == "evaluated".
C. Destructive SessionRound replacement (create_session_rounds POST and
   session_detail PATCH changing count/order/type) returns 409 Conflict when
   attempts, submissions, consents, or recordings exist — zero cascade deletes!
   Safe in-place metadata PATCH edits and setup with zero dependent records succeed.
D. candidates.py candidate_action("forward") notification resolves company_name,
   match_val, and match_score_str cleanly with zero NameError.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

from datetime import timedelta
import json
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.test import RequestFactory
from django.utils import timezone

from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    ProctoringConsent,
    ProctoringRecording,
    SeekerMockAttempt,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.views.seeker_auth import _make_seeker_token

_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import candidates as cand_views, round_views, seeker_jobs, sessions as sess_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3A2IntegrityContainmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Between AI", email="hiring@between.indevs.in", password_hash="hash"
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Partner Key",
            secret_key="sk_test_phase3a2_partner",
            public_key="pk_test_phase3a2_partner",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Drive 3A2",
            job_title="Full Stack Intern",
            job_description="Build product",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": None},
            ],
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=60
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding", passing_score=60
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Neha Verma",
            email="neha@example.com",
            normalized_email="neha@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
            match_score=78.4,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Neha Verma", email="neha@example.com", password_hash="hash"
        )
        self.app = JobApplication.objects.create(
            seeker=self.seeker, session=self.session, candidate=self.candidate, status="applied"
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="5 * 2 = ?",
            options={"A": "10", "B": "12"},
            correct_option="A",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        Notification.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        SeekerMockAttempt.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _grant_prereqs(self, attempt):
        ProctoringConsent.objects.create(
            candidate=attempt.candidate,
            attempt=attempt,
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            location_mode="required_gps",
        )
        ProctoringRecording.objects.create(
            attempt=attempt,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=23.023,
            initial_lng=72.571,
            initial_accuracy_m=20.0,
            retention_expires_at=timezone.now() + timedelta(days=30),
        )

    def _post_tok(self, path, raw_token, payload=None):
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw_token}",
        )

    # ── A. mock_submit() and submit_mock_attempt() Integrity ─────────────────

    def test_mock_submit_ignores_forged_scores_locks_and_supports_idempotency(self):
        # 1. Coding attempt with forged score=100 & recommendation -> unverified, score=None
        att_code, raw_code, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att_code)
        r1 = round_views.mock_submit(
            self._post_tok(
                "/api/v1/test/mock-submit",
                raw_code,
                {"score": 100, "recommendation": "Strong Hire", "all_passed": True, "idempotency_key": "ms-c1"},
            )
        )
        self.assertEqual(r1.status_code, 200)
        d1 = json.loads(r1.content)["data"]
        self.assertFalse(d1["verified"])
        self.assertEqual(d1["verification_status"], "unverified")
        self.assertFalse(d1["result_released"])
        self.assertNotIn("score", d1)

        att_code.refresh_from_db()
        self.assertIsNone(att_code.overall_score)
        self.assertIsNone(att_code.coding_score)
        self.assertIsNotNone(att_code.locked_at)
        self.assertEqual(att_code.status, "submitted")
        self.assertEqual(att_code.interview_recommendation, "")

        # Idempotent replay -> 200
        r_rep = round_views.mock_submit(
            self._post_tok(
                "/api/v1/test/mock-submit",
                raw_code,
                {"score": 100, "recommendation": "Strong Hire", "all_passed": True, "idempotency_key": "ms-c1"},
            )
        )
        self.assertEqual(r_rep.status_code, 200)
        self.assertTrue(json.loads(r_rep.content)["data"]["idempotent_replay"])

        # Locked attempt with different key -> 409
        r_conflict = round_views.mock_submit(
            self._post_tok("/api/v1/test/mock-submit", raw_code, {"score": 99, "idempotency_key": "ms-c2"})
        )
        self.assertEqual(r_conflict.status_code, 409)

        # 2. MCQ attempt with valid served questions + answers derives score server-side, ignoring forged score=100
        att_mcq, raw_mcq, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att_mcq.mcq_questions_served = [str(self.q1.id)]
        att_mcq.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att_mcq)
        r_mcq = round_views.mock_submit(
            self._post_tok(
                "/api/v1/test/mock-submit",
                raw_mcq,
                {"score": 100, "answers": {str(self.q1.id): "B"}},
            )
        )
        self.assertEqual(r_mcq.status_code, 200)
        dm = json.loads(r_mcq.content)["data"]
        self.assertTrue(dm["verified"])
        self.assertEqual(dm["verification_status"], "server_scored_unreleased")
        self.assertFalse(dm["result_released"])
        self.assertNotIn("score", dm)
        att_mcq.refresh_from_db()
        self.assertEqual(att_mcq.mcq_score, 0.0)
        self.assertEqual(att_mcq.overall_score, 0.0)

    def test_seeker_mock_attempt_locks_and_does_not_trust_client_coding_all_passed(self):
        tok = _make_seeker_token(self.seeker)
        # Aptitude practice scores server-side and locks against re-submission
        apt = SeekerMockAttempt.objects.create(
            seeker=self.seeker,
            attempt_type="aptitude",
            status="in_progress",
            questions=[{"question_text": "1+1?", "options": ["1", "2"], "correct_option": 1}],
        )
        r_apt = round_views.submit_mock_attempt(
            self.factory.post(
                f"/api/v1/seeker/mock-interview/{apt.id}/submit",
                data=json.dumps({"answers": {"0": 1}}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {tok}",
            ),
            str(apt.id),
        )
        self.assertEqual(r_apt.status_code, 200)
        self.assertEqual(json.loads(r_apt.content)["data"]["score"], 100.0)

        r_apt_again = round_views.submit_mock_attempt(
            self.factory.post(
                f"/api/v1/seeker/mock-interview/{apt.id}/submit",
                data=json.dumps({"answers": {"0": 0}}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {tok}",
            ),
            str(apt.id),
        )
        self.assertEqual(r_apt_again.status_code, 409)

        # Coding practice does NOT trust client all_passed
        code_mock = SeekerMockAttempt.objects.create(
            seeker=self.seeker,
            attempt_type="coding",
            status="in_progress",
            questions=[{"slug": "two-sum"}],
        )
        r_code = round_views.submit_mock_attempt(
            self.factory.post(
                f"/api/v1/seeker/mock-interview/{code_mock.id}/submit",
                data=json.dumps({"answers": {"two-sum": {"all_passed": True, "results": []}}}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {tok}",
            ),
            str(code_mock.id),
        )
        self.assertEqual(r_code.status_code, 200)
        cd = json.loads(r_code.content)["data"]
        self.assertIsNone(cd["score"])
        self.assertFalse(cd["feedback"]["verified"])
        self.assertEqual(cd["feedback"]["verification_status"], "pending_verification")

    # ── B. Unreleased MCQ Results Protected Across Candidate APIs ────────────

    def test_unreleased_mcq_scores_hidden_from_candidate_but_visible_to_recruiter(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att.mcq_questions_served = [str(self.q1.id)]
        att.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            r_sub = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "A"}, "idempotency_key": "rel-1"})
            )
        self.assertEqual(r_sub.status_code, 200)
        sub_data = json.loads(r_sub.content)["data"]
        self.assertNotIn("score", sub_data)
        self.assertNotIn("correct_count", sub_data)
        self.assertNotIn("total_count", sub_data)
        self.assertFalse(sub_data["result_released"])

        # Replay also omits unreleased score
        r_rep = round_views.submit_mcq(
            self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "A"}, "idempotency_key": "rel-1"})
        )
        self.assertEqual(r_rep.status_code, 200)
        rep_data = json.loads(r_rep.content)["data"]
        self.assertNotIn("score", rep_data)
        self.assertTrue(rep_data["idempotent_replay"])

        tok = _make_seeker_token(self.seeker)
        # 1. Missing result_announcement_date -> unreleased (score & passing_score hidden)
        r_apps1 = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        self.assertEqual(r_apps1.status_code, 200)
        round1 = json.loads(r_apps1.content)["data"]["applications"][0]["rounds"][0]
        self.assertFalse(round1["result_released"])
        self.assertIsNone(round1["score"])
        self.assertIsNone(round1["passing_score"])

        # 2. Future result_announcement_date -> still unreleased (also verify rejection_reason leaks no score)
        future_iso = (timezone.now() + timedelta(days=3)).isoformat()
        self.session.rounds = [
            {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": future_iso},
            {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": None},
        ]
        self.session.save(update_fields=["rounds"])
        self.candidate.status = "rejected"
        self.candidate.save(update_fields=["status"])
        r_apps2 = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        app2 = json.loads(r_apps2.content)["data"]["applications"][0]
        self.assertIsNone(app2["rounds"][0]["score"])
        self.assertNotIn("100", str(app2.get("rejection_reason") or ""))

        # 3. Recruiter API-key endpoint still sees internal score
        r_rec = round_views.get_applicant_results(
            self.factory.get(
                f"/api/v1/sessions/{self.session.id}/applicant-results",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_rec.status_code, 200)
        rec_att = json.loads(r_rec.content)["data"][0]["attempts"][0]
        self.assertEqual(rec_att["mcq_score"], 100.0)

        # 4. Past result_announcement_date alone does NOT release under Phase 3B (recruiter approval required)
        past_iso = (timezone.now() - timedelta(hours=1)).isoformat()
        self.session.rounds = [
            {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": past_iso},
            {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": None},
        ]
        self.session.save(update_fields=["rounds"])
        r_apps3 = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        round3 = json.loads(r_apps3.content)["data"]["applications"][0]["rounds"][0]
        self.assertFalse(round3["result_released"])
        self.assertIsNone(round3["score"])

        # 5. Even attempt.status == "evaluated" alone does NOT release until approve_result_release()
        att.status = "evaluated"
        att.save(update_fields=["status"])
        r_apps4 = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        round4 = json.loads(r_apps4.content)["data"]["applications"][0]["rounds"][0]
        self.assertFalse(round4["result_released"])
        self.assertIsNone(round4["score"])

        # 6. After explicit recruiter approval (with include_score=True) -> released to candidate
        from api.services.assessment_result_release_service import approve_result_release
        approve_result_release(
            str(att.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="Strong quantitative foundation.",
            include_score=True,
            reason="Reviewed and approved",
        )
        r_apps5 = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        round5 = json.loads(r_apps5.content)["data"]["applications"][0]["rounds"][0]
        self.assertTrue(round5["result_released"])
        self.assertEqual(round5["score"], 100.0)
        self.assertEqual(round5["feedback"], "Strong quantitative foundation.")

    # ── C. Prevent Destructive SessionRound Replacement ──────────────────────

    def test_destructive_round_replacement_blocked_while_safe_edits_allowed(self):
        # 1. Session with NO dependent records: POST rebuild + PATCH succeed
        empty_sess = Session.objects.create(
            company=self.company, name="Fresh", job_title="Intern", job_description="JD", status="active"
        )
        r_empty_post = round_views.create_session_rounds(
            self.factory.post(
                f"/api/v1/sessions/{empty_sess.id}/rounds",
                data=json.dumps({"rounds": [{"order": 1, "name": "MCQ", "round_type": "mcq"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(empty_sess.id),
        )
        self.assertEqual(r_empty_post.status_code, 200)
        r_empty_patch = sess_views.session_detail(
            self.factory.patch(
                f"/api/v1/sessions/{empty_sess.id}",
                data=json.dumps({"rounds": [{"order": 1, "name": "Coding", "round_type": "coding"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(empty_sess.id),
        )
        self.assertEqual(r_empty_patch.status_code, 200)

        # 2. Session with OPEN attempt -> destructive POST/PATCH return 409; safe metadata PATCH succeeds in-place
        orig_sr_id = self.round_mcq.id
        att, _raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        r_block_post = round_views.create_session_rounds(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/rounds",
                data=json.dumps({"rounds": [{"order": 1, "name": "Replaced", "round_type": "mcq"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_block_post.status_code, 409)
        self.assertEqual(json.loads(r_block_post.content)["code"], "destructive_round_replacement_blocked")
        self.assertTrue(ApplicantRoundAttempt.objects.filter(id=att.id).exists())

        r_block_type = sess_views.session_detail(
            self.factory.patch(
                f"/api/v1/sessions/{self.session.id}",
                data=json.dumps({
                    "rounds": [
                        {"order": 1, "name": "Aptitude", "round_type": "coding"},
                        {"order": 2, "name": "Coding", "round_type": "coding"},
                    ]
                }),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_block_type.status_code, 409)

        # Safe in-place metadata PATCH (same order & round_type) -> 200, same SessionRound ID & attempt intact
        r_safe_patch = sess_views.session_detail(
            self.factory.patch(
                f"/api/v1/sessions/{self.session.id}",
                data=json.dumps({
                    "rounds": [
                        {"order": 1, "name": "Aptitude Renamed", "round_type": "mcq", "passing_score": 70},
                        {"order": 2, "name": "Coding", "round_type": "coding", "passing_score": 60},
                    ]
                }),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_safe_patch.status_code, 200)
        self.round_mcq.refresh_from_db()
        self.assertEqual(self.round_mcq.id, orig_sr_id)
        self.assertEqual(self.round_mcq.name, "Aptitude Renamed")
        self.assertEqual(self.round_mcq.passing_score, 70)
        self.assertTrue(ApplicantRoundAttempt.objects.filter(id=att.id).exists())

        # 3. Submitted attempt + ProctoringConsent + ProctoringRecording -> counts reported & zero cascades
        att.status = "submitted"
        att.locked_at = timezone.now()
        att.save(update_fields=["status", "locked_at"])
        self._grant_prereqs(att)
        r_block_sub = sess_views.session_detail(
            self.factory.patch(
                f"/api/v1/sessions/{self.session.id}",
                data=json.dumps({"rounds": [{"order": 1, "name": "Only One", "round_type": "mcq"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_block_sub.status_code, 409)
        deps = json.loads(r_block_sub.content)["dependent_records"]
        self.assertEqual(deps["attempts"], 1)
        self.assertEqual(deps["submitted_attempts"], 1)
        self.assertEqual(deps["proctoring_consents"], 1)
        self.assertEqual(deps["proctoring_recordings"], 1)
        self.assertEqual(ProctoringConsent.objects.filter(attempt=att).count(), 1)
        self.assertEqual(ProctoringRecording.objects.filter(attempt=att).count(), 1)

    # ── D. candidates.py Notification Regression Fix ─────────────────────────

    def test_candidate_action_forward_notification_has_no_nameerror(self):
        with patch("api.views.candidates.send_status_update_to_seeker") as mock_email:
            resp = cand_views.candidate_action(
                self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{self.candidate.id}/action",
                    data=json.dumps({"action": "forward"}),
                    content_type="application/json",
                    HTTP_X_API_KEY=self.api_key.secret_key,
                ),
                str(self.session.id),
                str(self.candidate.id),
            )
        self.assertEqual(resp.status_code, 200)
        notif = Notification.objects.get(seeker=self.seeker)
        self.assertIn("Between AI", notif.message)
        self.assertNotIn("78%", notif.message)
        self.assertNotIn("Match", notif.message)
        self.assertNotIn("shortlisted", notif.title.lower())
        self.assertNotIn("shortlisted", notif.message.lower())
        mock_email.assert_called_once()
        self.assertEqual(mock_email.call_args.kwargs["company_name"], "Between AI")
        self.assertNotIn("match_score", mock_email.call_args.kwargs)
