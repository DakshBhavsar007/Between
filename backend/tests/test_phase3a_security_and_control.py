"""
Phase 3A — Token Security, Single-Attempt Locking & Human-Control Tests
───────────────────────────────────────────────────────────────────────
Covers Sections 8A–8E:
A. Hashed token auth, revocation, expiry, legacy fallback strictly for
   token_hash IS NULL, zero raw token exposure in API responses/notifications.
B. Single-attempt locking, submission_idempotency_key replay, conflicting
   duplicate rejection, locked attempt rejection.
C. Human-control safeguards: high/low MCQ, high/low Coding, AI interview
   completion, and resume match_score NEVER auto-hire, auto-reject, or change
   pipeline_stage; manual pipeline transitions still work cleanly.
D. Coding score integrity: client all_passed=True cannot establish an
   authoritative pass; execute_problem_code is never called by submit_coding.
E. Recruiter API-key compatibility preserved (get_applicant_results,
   generate_test_links with single-round support).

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
    CandidateStageEvent,
    Company,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    ProctoringConsent,
    ProctoringRecording,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import (
    get_invitation_status,
    hash_invitation_token,
    issue_round_invitation,
    resolve_attempt_by_token,
    revoke_invitation,
)
from api.services.candidate_pipeline_service import transition_candidate_stage

# Stub agents.interview_agent without evicting transitive PyO3/cryptography imports.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
_fake_interview_mod = MagicMock()
sys.modules["agents.interview_agent"] = _fake_interview_mod
try:
    from api.views import jobs, round_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3ASecurityAndControlTests(unittest.TestCase):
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
            name="Between",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Partner Key",
            secret_key="sk_test_phase3a_partner",
            public_key="pk_test_phase3a_partner",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Intern Drive",
            job_title="Full Stack Developer Intern",
            job_description="Build AI tools",
            rounds=[
                {"order": 1, "name": "Aptitude", "type": "mcq"},
                {"order": 2, "name": "Coding", "type": "coding"},
                {"order": 3, "name": "AI Interview", "type": "interview"},
            ],
            criteria={"min_match_score": 85},
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=50
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding", passing_score=50
        )
        self.round_ai = SessionRound.objects.create(
            session=self.session, round_type="interview", round_number=3, name="AI Interview", passing_score=50
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Priya Sharma",
            email="priya@example.com",
            normalized_email="priya@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
            match_score=10.0,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Priya Sharma", email="priya@example.com", password_hash="hash"
        )
        self.app = JobApplication.objects.create(
            seeker=self.seeker, session=self.session, candidate=self.candidate, status="applied"
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2 + 2 = ?",
            options={"A": "3", "B": "4"},
            correct_option="B",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        Notification.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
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
            initial_accuracy_m=30.0,
            retention_expires_at=timezone.now() + timedelta(days=30),
        )

    def _post_tok(self, path, raw_token, payload=None):
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw_token}",
        )

    # ── A. Token Security ────────────────────────────────────────────────────

    def test_hashed_token_lifecycle_and_legacy_fallback_isolation(self):
        attempt, raw_token, created = issue_round_invitation(self.candidate, self.round_mcq)
        self.assertTrue(created)
        self.assertIsNotNone(raw_token)
        # Raw token is NOT stored in DB
        self.assertEqual(attempt.token_hash, hash_invitation_token(raw_token))
        self.assertNotEqual(attempt.access_token, raw_token)
        self.assertTrue(attempt.access_token.startswith("hashed:"))
        self.assertEqual(attempt.token_prefix, raw_token[:8])

        # Re-issuing returns existing row with raw_token=None (never re-exposed)
        same_att, second_raw, created2 = issue_round_invitation(self.candidate, self.round_mcq)
        self.assertFalse(created2)
        self.assertIsNone(second_raw)
        self.assertEqual(same_att.id, attempt.id)

        # Valid raw token accepted via hash
        resolved, err = resolve_attempt_by_token(raw_token)
        self.assertIsNone(err)
        self.assertEqual(resolved.id, attempt.id)

        # Sentinel access_token CANNOT authenticate hashed rows
        resolved_sentinel, err_sentinel = resolve_attempt_by_token(attempt.access_token)
        self.assertIsNone(resolved_sentinel)
        self.assertEqual(err_sentinel[0], 401)

        # Wrong token rejected
        self.assertEqual(resolve_attempt_by_token("wrong-token")[1][0], 401)

        # Revoked token rejected
        revoke_invitation(attempt, "Superseded")
        self.assertEqual(get_invitation_status(attempt), "revoked")
        self.assertEqual(resolve_attempt_by_token(raw_token)[1][1], "token_revoked")

        # Expired token rejected
        att_exp, raw_exp, _ = issue_round_invitation(self.candidate, self.round_coding)
        ApplicantRoundAttempt.objects.filter(id=att_exp.id).update(
            token_expires_at=timezone.now() - timedelta(minutes=5)
        )
        self.assertEqual(resolve_attempt_by_token(raw_exp)[1][1], "token_expired")

        # Legacy token_hash=NULL compatibility is default-OFF; verify fail-closed default and explicit opt-in
        legacy = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.round_ai,
            access_token="legacy-plain-tok-only",
            token_hash=None,
            token_expires_at=timezone.now() + timedelta(days=2),
            status="pending",
        )
        self.assertEqual(resolve_attempt_by_token("legacy-plain-tok-only")[1][1], "invalid_token")
        from django.test import override_settings
        with override_settings(ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=True):
            leg_res, leg_err = resolve_attempt_by_token("legacy-plain-tok-only")
            self.assertIsNone(leg_err)
            self.assertEqual(leg_res.id, legacy.id)
            revoke_invitation(legacy, "Revoke legacy")
            self.assertEqual(resolve_attempt_by_token("legacy-plain-tok-only")[1][1], "token_revoked")

    def test_no_raw_token_exposed_in_results_validate_or_generate_replay(self):
        att1, raw1, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att2, raw2, _ = issue_round_invitation(self.candidate, self.round_coding)

        # validate_test_token must NOT expose sibling raw token or sentinel
        val = round_views.validate_test_token(
            self.factory.post(
                "/api/v1/test/validate-token",
                data=json.dumps({"token": raw1}),
                content_type="application/json",
            )
        )
        self.assertEqual(val.status_code, 200)
        val_text = val.content.decode("utf-8")
        self.assertNotIn(raw2, val_text)
        self.assertNotIn(att2.access_token, val_text)
        siblings = json.loads(val_text)["data"]["sibling_rounds"]
        self.assertTrue(all("token" not in s and "token_prefix" in s for s in siblings))

        # get_applicant_results (partner API key) must NOT expose raw tokens
        res = round_views.get_applicant_results(
            self.factory.get(
                f"/api/v1/sessions/{self.session.id}/applicant-results",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(res.status_code, 200)
        res_text = res.content.decode("utf-8")
        self.assertNotIn(raw1, res_text)
        self.assertNotIn(raw2, res_text)
        self.assertNotIn(att1.access_token, res_text)
        self.assertIn(att1.token_prefix, res_text)

        # generate_test_links single-round issuance: returns raw token ONLY on first create
        gen1 = round_views.generate_test_links(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/generate-test-links",
                data=json.dumps({"candidate_ids": [str(self.candidate.id)], "round_id": str(self.round_ai.id)}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(gen1.status_code, 200)
        link1 = json.loads(gen1.content)["data"][0]["links"][0]
        self.assertIn("token", link1)
        ai_raw = link1["token"]

        gen2 = round_views.generate_test_links(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/generate-test-links",
                data=json.dumps({"candidate_ids": [str(self.candidate.id)], "round_id": str(self.round_ai.id)}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(gen2.status_code, 200)
        gen2_text = gen2.content.decode("utf-8")
        self.assertNotIn(ai_raw, gen2_text)
        self.assertTrue(json.loads(gen2_text)["data"][0]["links"][0]["already_issued"])

    # ── B & C. Submission Protection + Human Control ─────────────────────────

    def test_mcq_submission_idempotency_lock_and_no_auto_hire_or_reject(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att.mcq_questions_served = [str(self.q1.id)]
        att.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter"), patch(
            "api.services.email_service.send_round_score_to_seeker"
        ) as mock_score_email:
            # First submit (low score 0%) MUST NOT auto-reject candidate or application
            r1 = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "A"}, "idempotency_key": "mcq-k1"})
            )
            self.assertEqual(r1.status_code, 200)
            mock_score_email.assert_not_called()
            d1 = json.loads(r1.content)["data"]
            # Phase 3A.2: unreleased MCQ score/counts/thresholds are omitted from candidate responses.
            self.assertNotIn("score", d1)
            self.assertNotIn("correct_count", d1)
            self.assertNotIn("total_count", d1)
            self.assertNotIn("advisory_status", d1["advisory"])
            self.assertFalse(d1["result_released"])
            self.assertFalse(d1["idempotent_replay"])
            self.assertFalse(d1["result_email_released"])
            self.assertTrue(d1["advisory"]["human_review_required"])
            self.assertFalse(d1["advisory"]["auto_decision_applied"])

            self.candidate.refresh_from_db()
            self.app.refresh_from_db()
            self.assertEqual(self.candidate.status, "new")
            self.assertEqual(self.candidate.pipeline_stage, "applied")
            self.assertEqual(self.app.status, "applied")
            att.refresh_from_db()
            self.assertEqual(att.mcq_score, 0.0)
            self.assertIsNotNone(att.locked_at)

            # Identical retry with same idempotency key -> idempotent replay (200)
            r_replay = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "A"}, "idempotency_key": "mcq-k1"})
            )
            self.assertEqual(r_replay.status_code, 200)
            self.assertTrue(json.loads(r_replay.content)["data"]["idempotent_replay"])

            # Conflicting retry with same key -> 409, original score preserved
            r_conflict = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "B"}, "idempotency_key": "mcq-k1"})
            )
            self.assertEqual(r_conflict.status_code, 409)
            att.refresh_from_db()
            self.assertEqual(att.mcq_score, 0.0)

            # Different key / no key against locked attempt -> 409
            r_locked = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "B"}})
            )
            self.assertEqual(r_locked.status_code, 409)

        # Verify manual transition via candidate_pipeline_service still works
        updated, evt, replayed = transition_candidate_stage(
            str(self.candidate.id), "aptitude", "hm@between.indevs.in", "hiring_manager", reason="Manual review"
        )
        self.assertEqual(updated.pipeline_stage, "aptitude")
        self.assertFalse(replayed)
        self.assertEqual(evt.to_stage, "aptitude")

    def test_high_mcq_score_does_not_auto_hire_or_advance(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att.mcq_questions_served = [str(self.q1.id)]
        att.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter"), patch(
            "api.services.email_service.send_round_score_to_seeker"
        ) as mock_score_email:
            resp = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "B"}})
            )
        mock_score_email.assert_not_called()
        self.assertEqual(resp.status_code, 200)
        self.candidate.refresh_from_db()
        self.app.refresh_from_db()
        self.assertEqual(self.candidate.status, "new")
        self.assertEqual(self.candidate.pipeline_stage, "applied")
        self.assertEqual(self.app.status, "applied")
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=self.candidate).count(), 1)

    # ── D. Coding Score Integrity ────────────────────────────────────────────

    def test_coding_submit_unverified_never_trusts_client_or_executes_sandbox(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att)

        with patch("api.views.round_views.execute_problem_code") as mock_exec, patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            resp = round_views.submit_coding(
                self._post_tok(
                    "/api/v1/test/submit-coding",
                    raw,
                    {
                        "idempotency_key": "code-k1",
                        "submissions": [
                            {"slug": "two-sum", "language": "python", "code": "def f(): pass", "all_passed": True}
                        ],
                    },
                )
            )
            mock_exec.assert_not_called()

        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)["data"]
        self.assertIsNone(body["score"])
        self.assertIsNone(body["authoritative_pass"])
        self.assertFalse(body["verified"])
        self.assertEqual(body["verification_status"], "pending_verification")
        self.assertEqual(body["client_reported_passed_count"], 1)

        att.refresh_from_db()
        self.assertIsNone(att.coding_score)
        self.assertIsNone(att.overall_score)
        self.assertIsNotNone(att.locked_at)
        self.assertFalse(att.coding_submissions[0]["verified"])

        # Candidate NOT auto-hired or auto-rejected
        self.candidate.refresh_from_db()
        self.app.refresh_from_db()
        self.assertEqual(self.candidate.status, "new")
        self.assertEqual(self.candidate.pipeline_stage, "applied")
        self.assertEqual(self.app.status, "applied")

        # Duplicate replay returns 200; overwrite attempt returns 409
        replay = round_views.submit_coding(
            self._post_tok(
                "/api/v1/test/submit-coding",
                raw,
                {
                    "idempotency_key": "code-k1",
                    "submissions": [
                        {"slug": "two-sum", "language": "python", "code": "def f(): pass", "all_passed": True}
                    ],
                },
            )
        )
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(json.loads(replay.content)["data"]["idempotent_replay"])

        conflict = round_views.submit_coding(
            self._post_tok(
                "/api/v1/test/submit-coding",
                raw,
                {"submissions": [{"slug": "two-sum", "language": "python", "code": "changed", "all_passed": True}]},
            )
        )
        self.assertEqual(conflict.status_code, 409)

    def test_finalize_interview_locks_attempt_and_never_auto_transitions(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_ai)
        att.interview_transcript = [{"q": "Explain REST", "a": "Stateless HTTP"}]
        att.save(update_fields=["interview_transcript"])
        self._grant_prereqs(att)

        fake_agent = MagicMock()
        fake_agent.generate_interview_summary.return_value = {
            "overall_score": 95,
            "detailed_summary": "Strong",
            "recommendation": "Strong Hire",
            "hiring_likelihood": "high",
        }
        with patch("api.views.round_views.InterviewAgent", return_value=fake_agent), patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            r1 = round_views.finalize_interview(
                self._post_tok("/api/v1/test/finalize-interview", raw, {"idempotency_key": "int-k1"})
            )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(fake_agent.generate_interview_summary.call_count, 1)

            # Replay does NOT invoke LLM a second time
            r2 = round_views.finalize_interview(
                self._post_tok("/api/v1/test/finalize-interview", raw, {"idempotency_key": "int-k1"})
            )
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(json.loads(r2.content)["data"]["idempotent_replay"])
            self.assertEqual(fake_agent.generate_interview_summary.call_count, 1)

            # Attempt with different key returns 409
            r3 = round_views.finalize_interview(
                self._post_tok("/api/v1/test/finalize-interview", raw, {"idempotency_key": "int-k2"})
            )
            self.assertEqual(r3.status_code, 409)

        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.pipeline_stage, "applied")
        self.assertEqual(self.candidate.status, "new")

    def test_match_score_calculation_never_auto_rejects(self):
        with patch("api.views.jobs.calculate_unified_match_score", return_value=(12.0, {})):
            jobs._calculate_match_score(self.candidate, self.session)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.status, "new")
        self.assertEqual(self.candidate.pipeline_stage, "applied")
        self.assertEqual(self.candidate.recommendation, "Weak")
