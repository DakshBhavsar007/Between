"""
Phase 3A.1 — Residual Security Containment Regression Tests
───────────────────────────────────────────────────────────
Covers:
A. mock_switch_round authentication, ownership, forged IDs, cross-session
   protection, and submitted/locked attempt immutability (never clears locked_at).
B. Unsafe local Python exec() & Node.js subprocess fallbacks disabled;
   fail-closed HTTP 503 on provider outages, HTTP 429 on fail-closed rate limit,
   attempt state/round/slug/payload validation, and redacted logs.
C. Eager multi-round dead-token creation removed from create_session_rounds,
   session_detail, candidate_action("forward"), and my_applications (GET),
   ensuring single-round generate_test_links(round_id=...) yields usable tokens.
D. Premature MCQ score email disabled on submit_mcq while preserving recruiter
   submission notification and email_service.send_round_score_to_seeker().

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

from datetime import timedelta
import json
import logging
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.test import RequestFactory
from django.utils import timezone

from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    CodingProblem,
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
from api.services import email_service, piston_sandbox
from api.views.seeker_auth import _make_seeker_token
from api.services.assessment_invitation_service import issue_round_invitation
from api.services.piston_sandbox import (
    SandboxRateLimitError,
    SandboxUnavailableError,
    _local_js_fallback,
    _local_python_fallback,
    acquire_piston_token_distributed,
    execute_in_piston,
)

# Stub agents.interview_agent without evicting transitive PyO3/cryptography imports.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import candidates as cand_views, round_views, seeker_jobs, sessions as sess_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3A1ResidualContainmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        piston_sandbox._LOCAL_RL_BUCKETS.clear()

        self.company = Company.objects.create(
            name="Between", email="hiring@between.indevs.in", password_hash="hash"
        )
        self.other_company = Company.objects.create(
            name="OtherCo", email="other@example.com", password_hash="hash"
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Partner Key",
            secret_key="sk_test_phase3a1_partner",
            public_key="pk_test_phase3a1_partner",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Drive A",
            job_title="Backend Intern",
            job_description="Build APIs",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude", "round_type": "mcq"},
                {"order": 2, "name": "Coding", "round_type": "coding"},
            ],
        )
        self.other_session = Session.objects.create(
            company=self.other_company,
            name="Drive B",
            job_title="Other Role",
            job_description="Other JD",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=50
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding",
            passing_score=50,
            coding_problems=[{"slug": "two-sum-3a1", "difficulty": "easy"}],
        )
        self.other_round = SessionRound.objects.create(
            session=self.other_session, round_type="mcq", round_number=1, name="Other MCQ", passing_score=50
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Asha Patel",
            email="asha@example.com",
            normalized_email="asha@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        self.other_candidate = Candidate.objects.create(
            session=self.other_session,
            name="Rohan Rao",
            email="rohan@example.com",
            normalized_email="rohan@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Asha Patel", email="asha@example.com", password_hash="hash"
        )
        self.app = JobApplication.objects.create(
            seeker=self.seeker, session=self.session, candidate=self.candidate, status="applied"
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="3 + 3 = ?",
            options={"A": "5", "B": "6"},
            correct_option="B",
        )
        self.problem = CodingProblem.objects.create(
            slug="two-sum-3a1",
            title="Two Sum",
            difficulty="easy",
            description="Return indices",
            examples=[],
            constraints=[],
            starter_code={"python": "def solve(nums):\n    pass\n", "javascript": "function solve(nums) {}\n"},
            test_cases=[{"input": [1, 2], "expected_output": 3}],
        )
        self.other_problem = CodingProblem.objects.create(
            slug="foreign-prob-3a1",
            title="Foreign",
            difficulty="easy",
            description="Not in round",
            examples=[],
            constraints=[],
            starter_code={"python": "def solve(x):\n    return x\n"},
            test_cases=[{"input": 1, "expected_output": 1}],
        )

    def tearDown(self):
        piston_sandbox._LOCAL_RL_BUCKETS.clear()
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
        CodingProblem.objects.all().delete()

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
            initial_accuracy_m=25.0,
            retention_expires_at=timezone.now() + timedelta(days=30),
        )

    def _post_tok(self, path, raw_token=None, payload=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {raw_token}"} if raw_token else {}
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            **headers,
        )

    def _make_seeker_jwt(self):
        return _make_seeker_token(self.seeker)

    # ── A. mock_switch_round Containment ─────────────────────────────────────

    def test_mock_switch_round_requires_auth_rejects_forged_ids_and_preserves_locks(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        other_att, other_raw, _ = issue_round_invitation(self.other_candidate, self.other_round)

        # 1. Unauthenticated (missing / invalid token) -> 401
        r_no_auth = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", payload={"candidate_id": str(self.candidate.id), "round_number": 2})
        )
        self.assertEqual(r_no_auth.status_code, 401)
        r_bad_auth = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", "bad-token", {"round_number": 2})
        )
        self.assertEqual(r_bad_auth.status_code, 401)

        # 2. Forged cross-session candidate_id / attempt_id / session_id -> 403
        r_forged_cand = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", raw, {"candidate_id": str(self.other_candidate.id), "round_number": 2})
        )
        self.assertEqual(r_forged_cand.status_code, 403)
        r_forged_att = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", raw, {"attempt_id": str(other_att.id)})
        )
        self.assertEqual(r_forged_att.status_code, 403)
        r_forged_sess = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", other_raw, {"session_id": str(self.session.id)})
        )
        self.assertEqual(r_forged_sess.status_code, 403)

        # 3. Authenticated open real recruitment attempt -> 403, zero mutation
        r_open = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", raw, {"round_number": 2, "is_mock_test": True})
        )
        self.assertEqual(r_open.status_code, 403)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.current_round_index, 1)
        self.assertEqual(self.candidate.status, "new")
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=self.candidate).count(), 1)

        # 4. Submitted & locked real attempt -> 409, locked_at & score strictly preserved
        lock_ts = timezone.now()
        att.status = "submitted"
        att.mcq_score = 80.0
        att.overall_score = 80.0
        att.submitted_at = lock_ts
        att.locked_at = lock_ts
        att.save()

        r_locked = round_views.mock_switch_round(
            self._post_tok("/api/v1/test/mock-switch-round", raw, {"round_number": 1})
        )
        self.assertEqual(r_locked.status_code, 409)
        att.refresh_from_db()
        self.assertIsNotNone(att.locked_at)
        self.assertEqual(att.status, "submitted")
        self.assertEqual(att.mcq_score, 80.0)
        self.assertEqual(att.overall_score, 80.0)

    # ── B. Unsafe Code Execution Containment ─────────────────────────────────

    def test_local_python_and_js_fallbacks_disabled_and_provider_failure_fails_closed(self):
        # Direct calls to disabled local fallbacks MUST raise SandboxUnavailableError
        with self.assertRaises(SandboxUnavailableError):
            _local_python_fallback("import os; os.system('echo owned')", [])
        with self.assertRaises(SandboxUnavailableError):
            _local_js_fallback("console.log('owned')", [])

        # Provider outage MUST fail closed (never call exec/subprocess, never succeed)
        secret_code = "def solve(nums): # SECRET_MARKER_98765\n    return 3"
        secret_input = "CUSTOM_INPUT_SECRET_4321"
        with patch.dict("os.environ", {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch(
            "api.services.piston_sandbox.requests.post", side_effect=ConnectionError("offline")
        ), patch(
            "api.services.piston_sandbox.redis_client"
        ) as mock_redis, self.assertLogs("api.services.piston_sandbox", level="WARNING") as cm:
            mock_redis.incr.return_value = 1
            mock_redis.expire.return_value = True
            with self.assertRaises(SandboxUnavailableError):
                execute_in_piston(secret_code, "python", [{"input": secret_input, "expected_output": 3}], func_name="solve")

        combined_logs = "\n".join(cm.output)
        self.assertNotIn("SECRET_MARKER_98765", combined_logs)
        self.assertNotIn("CUSTOM_INPUT_SECRET_4321", combined_logs)

    def test_rate_limiter_fails_closed_when_redis_unavailable(self):
        with patch("api.services.piston_sandbox.redis_client") as mock_redis:
            mock_redis.incr.side_effect = RuntimeError("redis down")
            results = [acquire_piston_token_distributed(max_per_minute=2) for _ in range(3)]
        self.assertEqual(results, [True, True, False])

    def test_run_code_and_seeker_mock_run_code_validation_and_503_429_responses(self):
        # Recruitment run_code checks
        att_code, raw_code, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att_code)
        att_mcq, raw_mcq, _ = issue_round_invitation(self.candidate, self.round_mcq)
        self._grant_prereqs(att_mcq)

        # Wrong round type -> 403
        r_wrong_round = round_views.run_code(
            self._post_tok("/api/v1/test/run-code", raw_mcq, {"code": "x=1", "language": "python", "slug": "two-sum-3a1"})
        )
        self.assertEqual(r_wrong_round.status_code, 403)

        # Problem slug not assigned to this round -> 403
        r_foreign_slug = round_views.run_code(
            self._post_tok("/api/v1/test/run-code", raw_code, {"code": "x=1", "language": "python", "slug": "foreign-prob-3a1"})
        )
        self.assertEqual(r_foreign_slug.status_code, 403)

        # Unsupported language -> 400
        r_bad_lang = round_views.run_code(
            self._post_tok("/api/v1/test/run-code", raw_code, {"code": "x=1", "language": "bash", "slug": "two-sum-3a1"})
        )
        self.assertEqual(r_bad_lang.status_code, 400)

        # Oversized code -> 400
        r_huge = round_views.run_code(
            self._post_tok("/api/v1/test/run-code", raw_code, {"code": "a" * 50001, "language": "python", "slug": "two-sum-3a1"})
        )
        self.assertEqual(r_huge.status_code, 400)

        # Provider unavailable -> 503 (never 200 all_passed)
        with patch("api.services.piston_sandbox.requests.post", side_effect=RuntimeError("down")):
            r_503 = round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw_code,
                    {"code": "def solve(nums): return 3", "language": "python", "slug": "two-sum-3a1"},
                )
            )
        self.assertEqual(r_503.status_code, 503)
        self.assertIn("temporarily unavailable", r_503.content.decode("utf-8").lower())

        # Rate limited -> 429 (when external execution opt-in is enabled)
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}, clear=False), \
             patch("api.services.piston_sandbox.execute_in_piston", side_effect=SandboxRateLimitError("rate limited")):
            r_429 = round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw_code,
                    {"code": "def solve(nums): return 3", "language": "python", "slug": "two-sum-3a1"},
                )
            )
        self.assertEqual(r_429.status_code, 429)

        # Locked attempt -> 409
        att_code.locked_at = timezone.now()
        att_code.status = "submitted"
        att_code.save(update_fields=["locked_at", "status"])
        r_locked = round_views.run_code(
            self._post_tok(
                "/api/v1/test/run-code",
                raw_code,
                {"code": "def solve(nums): return 3", "language": "python", "slug": "two-sum-3a1"},
            )
        )
        self.assertEqual(r_locked.status_code, 409)

        # Seeker mock run_code unauthenticated -> 401; provider outage -> 503
        r_seeker_unauth = round_views.seeker_mock_run_code(
            self.factory.post(
                "/api/v1/seeker/mock-interview/run-code",
                data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3a1"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_seeker_unauth.status_code, 401)

        tok = self._make_seeker_jwt()
        with patch("api.services.piston_sandbox.requests.post", side_effect=RuntimeError("down")):
            r_seeker_503 = round_views.seeker_mock_run_code(
                self.factory.post(
                    "/api/v1/seeker/mock-interview/run-code",
                    data=json.dumps({"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3a1"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok}",
                )
            )
        self.assertEqual(r_seeker_503.status_code, 503)

    # ── C. No Eager Multi-Round Dead-Token Creation ──────────────────────────

    def test_no_eager_dead_attempts_created_and_single_round_generation_works(self):
        # 1. create_session_rounds must NOT eagerly create dead ApplicantRoundAttempt rows
        sess_new = Session.objects.create(
            company=self.company, name="Clean Drive", job_title="Intern", job_description="JD", status="active"
        )
        cand_new = Candidate.objects.create(
            session=sess_new, name="Dev", email="dev@example.com", normalized_email="dev@example.com", pipeline_stage="applied"
        )
        r_create = round_views.create_session_rounds(
            self.factory.post(
                f"/api/v1/sessions/{sess_new.id}/rounds",
                data=json.dumps({
                    "rounds": [
                        {"order": 1, "name": "Aptitude", "round_type": "mcq"},
                        {"order": 2, "name": "AI Interview", "round_type": "interview"},
                    ]
                }),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(sess_new.id),
        )
        self.assertEqual(r_create.status_code, 200)
        self.assertEqual(SessionRound.objects.filter(session=sess_new).count(), 2)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=cand_new).count(), 0)

        # 2. session_detail round update (PATCH) must NOT eagerly create dead rows
        r_upd = sess_views.session_detail(
            self.factory.patch(
                f"/api/v1/sessions/{sess_new.id}",
                data=json.dumps({"rounds": [{"order": 1, "name": "Aptitude Updated", "round_type": "mcq"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(sess_new.id),
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=cand_new).count(), 0)

        # 3. Single-round generate_test_links now returns a usable one-time raw token
        sr1 = SessionRound.objects.get(session=sess_new, round_number=1)
        r_gen = round_views.generate_test_links(
            self.factory.post(
                f"/api/v1/sessions/{sess_new.id}/generate-test-links",
                data=json.dumps({"candidate_ids": [str(cand_new.id)], "round_id": str(sr1.id)}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(sess_new.id),
        )
        self.assertEqual(r_gen.status_code, 200)
        entry = json.loads(r_gen.content)["data"][0]["links"][0]
        self.assertIn("token", entry)
        self.assertFalse(entry["already_issued"])
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=cand_new).count(), 1)

        # 4. candidate_action("forward") must NOT create a dead attempt for next round
        with patch("api.views.candidates.send_status_update_to_seeker"), patch(
            "api.views.candidates.send_round_unlocked_to_seeker"
        ):
            r_fwd = cand_views.candidate_action(
                self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{self.candidate.id}/action",
                    data=json.dumps({"action": "forward"}),
                    content_type="application/json",
                    HTTP_X_API_KEY=self.api_key.secret_key,
                ),
                str(self.session.id),
                str(self.candidate.id),
            )
        self.assertEqual(r_fwd.status_code, 200)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=self.candidate).count(), 0)

        # 5. my_applications (GET) must NOT create any ApplicantRoundAttempt rows
        tok = self._make_seeker_jwt()
        r_apps = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        self.assertEqual(r_apps.status_code, 200)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=self.candidate).count(), 0)

    # ── D. MCQ Premature Score Email Disabled ────────────────────────────────

    def test_mcq_submit_disables_premature_score_email_but_notifies_recruiter(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att.mcq_questions_served = [str(self.q1.id)]
        att.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter") as mock_rec, patch(
            "api.services.email_service.send_round_score_to_seeker"
        ) as mock_score:
            resp = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw, {"answers": {str(self.q1.id): "B"}})
            )
        self.assertEqual(resp.status_code, 200)
        mock_rec.assert_called_once()
        mock_score.assert_not_called()
        body = json.loads(resp.content)["data"]
        self.assertFalse(body["result_email_released"])
        # Underlying email helper remains intact for explicit Phase 3B release gating
        self.assertTrue(callable(email_service.send_round_score_to_seeker))
