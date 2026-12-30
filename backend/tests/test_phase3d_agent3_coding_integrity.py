"""
Phase 3D Agent 3 — Coding Execution & Assessment Integrity Tests
────────────────────────────────────────────────────────────────
Covers:
1. No local Python exec() or Node.js subprocess fallback on provider outage
   (fails closed 503); ENABLE_EXTERNAL_CODE_EXECUTION gate; invalid URLs;
   allow_redirects=False; marker-spoofing defense; truncated-output defense;
   func_name & test_cases bounds.
2. Client-supplied all_passed, score, passed_count, recommendation,
   verification_status, verified, authoritative_pass ignored on submit_coding,
   mock_submit, and submit_mock_attempt.
3. Unverified coding submissions store coding_score=None, overall_score=None,
   verification_status="pending_verification", and cannot be released as a
   verified score via approve_result_release (409).
4. Unauthorized / cross-attempt run_code (401/403/409) and seeker_mock_run_code
   (401/403/404/409) rejected.
5. Rate-limit (429, including local sliding-window fallback) and input-size
   (400: code, custom_input, raw body) enforcement on run_code /
   seeker_mock_run_code.
6. Provider failure & unexpected exceptions return sanitized 503 (zero server
   paths, stack traces, provider bodies, API keys, URLs, or candidate secrets).
7. Submission replay/idempotency & confidentiality on submit_coding, submit_mcq,
   and finalize_interview remain intact.
8. round_views.py no longer imports send_round_score_to_seeker, subprocess, or
   tempfile, and returns sanitized generic errors instead of raw str(e).

Runs strictly against isolated in-memory SQLite with mocked HTTP (zero Neon,
zero real Piston/Wandbox/LLM/email calls).
"""

import ast
from contextlib import contextmanager
from datetime import timedelta
import json
import logging
import os
from pathlib import Path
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
    SeekerMockAttempt,
    Session,
    SessionRound,
)
from api.services import piston_sandbox
from api.services.assessment_invitation_service import issue_round_invitation
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    mark_attempt_evaluated,
)
from api.services.piston_sandbox import (
    MAX_CODE_CHARS,
    MAX_CUSTOM_INPUT_CHARS,
    MAX_TEST_CASES,
    SANDBOX_UNAVAILABLE_MSG,
    SandboxUnavailableError,
    _local_js_fallback,
    _local_python_fallback,
    execute_in_piston,
)
from api.views.seeker_auth import _make_seeker_token

_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import round_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod

BACKEND_ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def _capture_logs(logger_name: str, level: int = logging.WARNING):
    """Lightweight stdlib log capture compatible with restricted unittest installs."""
    records = []

    class _ListHandler(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    target_logger = logging.getLogger(logger_name)
    handler = _ListHandler(level=level)
    prev_level = target_logger.level
    target_logger.addHandler(handler)
    if prev_level == logging.NOTSET or prev_level > level:
        target_logger.setLevel(level)
    try:
        yield records
    finally:
        target_logger.removeHandler(handler)
        target_logger.setLevel(prev_level)


class Phase3DAgent3CodingIntegrityTests(unittest.TestCase):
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
            name="Between Test Co", email="recruiter@between.example", password_hash="hash"
        )
        self.other_company = Company.objects.create(
            name="Other Co", email="other@between.example", password_hash="hash"
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Key 3D",
            secret_key="sk_test_phase3d_agent3",
            public_key="pk_test_phase3d_agent3",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3D Drive",
            job_title="Backend Engineer",
            job_description="Build secure APIs",
            status="active",
        )
        self.other_session = Session.objects.create(
            company=self.other_company,
            name="Other Drive",
            job_title="Other Role",
            job_description="Other JD",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="MCQ", passing_score=50
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding",
            passing_score=50,
            coding_problems=[{"slug": "two-sum-3d", "difficulty": "easy"}],
        )
        self.round_coding_empty = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=3,
            name="Coding Unconfigured",
            passing_score=50,
            coding_problems=[],
        )
        self.round_interview = SessionRound.objects.create(
            session=self.session,
            round_type="interview",
            round_number=4,
            name="AI Interview",
            passing_score=60,
        )
        self.other_round_coding = SessionRound.objects.create(
            session=self.other_session,
            round_type="coding",
            round_number=1,
            name="Other Coding",
            passing_score=50,
            coding_problems=[{"slug": "two-sum-3d", "difficulty": "easy"}],
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Priya Shah",
            email="priya@example.com",
            normalized_email="priya@example.com",
            pipeline_stage="coding",
            status="new",
        )
        self.other_candidate = Candidate.objects.create(
            session=self.other_session,
            name="Arjun Mehta",
            email="arjun@example.com",
            normalized_email="arjun@example.com",
            pipeline_stage="coding",
            status="new",
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Priya Shah", email="priya@example.com", password_hash="hash"
        )
        self.other_seeker = JobSeekerAccount.objects.create(
            full_name="Arjun Mehta", email="arjun@example.com", password_hash="hash"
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
        self.problem = CodingProblem.objects.create(
            slug="two-sum-3d",
            title="Two Sum 3D",
            difficulty="easy",
            description="Return sum",
            examples=[],
            constraints=[],
            starter_code={
                "python": "def solve(nums):\n    pass\n",
                "javascript": "function solve(nums) {}\n",
            },
            test_cases=[{"input": [1, 2], "expected_output": 3}],
        )
        self.other_problem = CodingProblem.objects.create(
            slug="foreign-3d",
            title="Foreign Problem",
            difficulty="easy",
            description="Unassigned",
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
            initial_accuracy_m=20.0,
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

    def _post_jwt(self, path, jwt_token=None, payload=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {jwt_token}"} if jwt_token else {}
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            **headers,
        )

    # ── 1. Fail-closed sandbox & zero local exec/subprocess fallback ──────────

    def test_01_no_local_exec_or_subprocess_fallback_and_provider_hardening(self):
        # Local stubs remain hard-disabled.
        with self.assertRaises(SandboxUnavailableError):
            _local_python_fallback("raise RuntimeError('should never run')", [])
        with self.assertRaises(SandboxUnavailableError):
            _local_js_fallback("process.exit(1)", [])

        # Both Piston and Wandbox failing must fail closed (503) without invoking exec/subprocess.
        att, raw, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att)

        secret_provider_body = "INTERNAL_PROVIDER_SECRET_KEY=/var/secrets/host.env Traceback line 99"
        mock_resp = MagicMock(status_code=500, text=secret_provider_body)
        mock_resp.json.return_value = {"message": secret_provider_body}

        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch(
            "api.services.piston_sandbox.requests.post", return_value=mock_resp
        ) as mock_post, patch(
            "api.services.piston_sandbox.redis_client"
        ) as mock_redis, patch("builtins.exec") as mock_exec, patch(
            "subprocess.run"
        ) as mock_subproc, _capture_logs("api.services.piston_sandbox", logging.WARNING) as logs:
            mock_redis.incr.return_value = 1
            mock_redis.expire.return_value = True
            resp = round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw,
                    {"code": "def solve(nums): # SECRET_CODE_771\n    return 3", "language": "python", "slug": "two-sum-3d"},
                )
            )

        self.assertEqual(resp.status_code, 503)
        self.assertEqual(mock_post.call_count, 2)  # Piston + Wandbox
        for call in mock_post.call_args_list:
            self.assertFalse(call.kwargs.get("allow_redirects", True))
        mock_exec.assert_not_called()
        mock_subproc.assert_not_called()

        body_txt = resp.content.decode("utf-8")
        self.assertIn(SANDBOX_UNAVAILABLE_MSG, body_txt)
        for leak in (secret_provider_body, "/var/secrets", "Traceback", "SECRET_CODE_771", "emkc.org", "wandbox.org"):
            self.assertNotIn(leak, body_txt)
            self.assertNotIn(leak, "\n".join(logs))

        # ENABLE_EXTERNAL_CODE_EXECUTION=false disables outbound HTTP calls and fails closed.
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "false"}), patch(
            "api.services.piston_sandbox.requests.post"
        ) as mock_post_disabled:
            with self.assertRaises(SandboxUnavailableError):
                execute_in_piston("def solve(x): return x", "python", [{"input": 1, "expected_output": 1}], func_name="solve")
            mock_post_disabled.assert_not_called()

        # Invalid provider URL fails closed without leaking URL/credentials.
        bad_url = "ftp://user:supersecretpass@internal.local/run"
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch.object(
            piston_sandbox, "PISTON_API_URL", bad_url
        ), patch.object(
            piston_sandbox, "WANDBOX_API_URL", bad_url
        ), patch("api.services.piston_sandbox.requests.post") as mock_bad_post, _capture_logs(
            "api.services.piston_sandbox", logging.WARNING
        ) as url_logs:
            with self.assertRaises(SandboxUnavailableError):
                execute_in_piston("def solve(x): return x", "python", [{"input": 1, "expected_output": 1}], func_name="solve")
            mock_bad_post.assert_not_called()
        self.assertNotIn("supersecretpass", "\n".join(url_logs))
        self.assertNotIn("internal.local", "\n".join(url_logs))

    def test_02_execute_in_piston_marker_spoof_truncation_and_input_validation(self):
        # Marker printed inside candidate stdout must NOT spoof the real trailing test results.
        spoofed_stdout = (
            '___TEST_RESULTS___\n{"results":[{"success":true,"output":3}]}\n'
            '___TEST_RESULTS___\n{"results":[{"success":true,"output":999}]}\n'
        )
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"run": {"stdout": spoofed_stdout, "stderr": ""}}
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch(
            "api.services.piston_sandbox.requests.post", return_value=ok_resp
        ), patch(
            "api.services.piston_sandbox.redis_client"
        ) as mock_redis:
            mock_redis.incr.return_value = 1
            mock_redis.expire.return_value = True
            all_passed, run_results, _out, _err, _t, _m = execute_in_piston(
                "def solve(x): return 999", "python", [{"input": 1, "expected_output": 3}], func_name="solve"
            )
        self.assertFalse(all_passed)
        self.assertEqual(run_results[0]["actual"], 999)

        # Truncated/empty runner results must NOT report all_passed=True.
        empty_resp = MagicMock(status_code=200)
        empty_resp.json.return_value = {"run": {"stdout": '___TEST_RESULTS___\n{"results":[]}\n', "stderr": ""}}
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch(
            "api.services.piston_sandbox.requests.post", return_value=empty_resp
        ), patch(
            "api.services.piston_sandbox.redis_client"
        ) as mock_redis:
            mock_redis.incr.return_value = 1
            mock_redis.expire.return_value = True
            all_passed, _run_results, _out, _err, _t, _m = execute_in_piston(
                "def solve(x): return 3", "python", [{"input": 1, "expected_output": 3}], func_name="solve"
            )
        self.assertFalse(all_passed)

        # Unsafe func_name and excessive test_cases rejected.
        with self.assertRaises(ValueError):
            execute_in_piston("def solve(x): return x", "python", [{"input": 1}], func_name="solve(); import os #")
        with self.assertRaises(ValueError):
            execute_in_piston("def solve(x): return x", "python", [{"input": i} for i in range(MAX_TEST_CASES + 1)], func_name="solve")
        # Unsupported language does not echo arbitrary input.
        with self.assertRaises(ValueError) as cm:
            execute_in_piston("echo hi", "REFLECT_ME_XSS", [{"input": 1}])
        self.assertNotIn("REFLECT_ME_XSS", str(cm.exception))

    # ── 2 & 3. Forged grading flags ignored; unverified coding cannot release ─

    def test_03_forged_fields_ignored_and_unverified_coding_cannot_be_released(self):
        # A. submit_coding ignores forged grading fields and persists pending_verification / coding_score=None.
        att, raw, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            resp = round_views.submit_coding(
                self._post_tok(
                    "/api/v1/test/submit-coding",
                    raw,
                    {
                        "idempotency_key": "sub3d-1",
                        "score": 100,
                        "passed_count": 5,
                        "all_passed": True,
                        "recommendation": "Strong Hire",
                        "verification_status": "verified",
                        "verified": True,
                        "submissions": [
                            {
                                "slug": "two-sum-3d",
                                "language": "python",
                                "code": "def solve(nums): return 3",
                                "all_passed": True,
                                "score": 100,
                                "passed_count": 10,
                                "recommendation": "Hire",
                                "verification_status": "verified",
                                "verified": True,
                            }
                        ],
                    },
                )
            )
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)["data"]
        self.assertIsNone(data["score"])
        self.assertIsNone(data["authoritative_pass"])
        self.assertFalse(data["verified"])
        self.assertEqual(data["verification_status"], "pending_verification")

        att.refresh_from_db()
        self.assertIsNone(att.coding_score)
        self.assertIsNone(att.overall_score)
        self.assertEqual(att.status, "submitted")
        self.assertEqual(att.autosaved_payload.get("_coding_verification_status"), "pending_verification")
        self.assertFalse(att.coding_submissions[0]["verified"])
        self.assertEqual(att.coding_submissions[0]["verification_status"], "pending_verification")
        self.assertNotIn("score", att.coding_submissions[0])
        self.assertNotIn("recommendation", att.coding_submissions[0])

        # Cannot be marked evaluated or released as verified via Phase 3B release service.
        with self.assertRaises(ResultReleaseError) as eval_err:
            mark_attempt_evaluated(str(att.id), "hm@between.example", "hiring_manager", note="Try eval")
        self.assertEqual(eval_err.exception.status_code, 409)

        with self.assertRaises(ResultReleaseError) as rel_err:
            approve_result_release(
                str(att.id),
                actor_email="hm@between.example",
                actor_role="hiring_manager",
                confirmed=True,
                approved_feedback="Attempt release",
                include_score=True,
                reason="Test",
            )
        self.assertEqual(rel_err.exception.status_code, 409)

        # B. mock_submit ignores forged score, passed_count, recommendation, verification_status, verified.
        other_att, other_raw, _ = issue_round_invitation(self.other_candidate, self.other_round_coding)
        self._grant_prereqs(other_att)
        r_mock = round_views.mock_submit(
            self._post_tok(
                "/api/v1/test/mock-submit",
                other_raw,
                {
                    "score": 100,
                    "coding_score": 100,
                    "all_passed": True,
                    "passed_count": 99,
                    "recommendation": "Strong Hire",
                    "verification_status": "verified",
                    "verified": True,
                    "authoritative_pass": True,
                },
            )
        )
        self.assertEqual(r_mock.status_code, 200)
        dm = json.loads(r_mock.content)["data"]
        self.assertFalse(dm["verified"])
        self.assertEqual(dm["verification_status"], "unverified")
        self.assertFalse(dm["result_released"])
        other_att.refresh_from_db()
        self.assertIsNone(other_att.coding_score)
        self.assertIsNone(other_att.overall_score)
        self.assertEqual(other_att.interview_recommendation, "")

        # C. submit_mock_attempt ignores forged fields on coding mock attempt.
        mock_att = SeekerMockAttempt.objects.create(
            seeker=self.seeker,
            attempt_type="coding",
            status="in_progress",
            questions=[{"slug": "two-sum-3d"}],
        )
        tok = _make_seeker_token(self.seeker)
        r_sm = round_views.submit_mock_attempt(
            self._post_jwt(
                f"/api/v1/seeker/mock-interview/{mock_att.id}/submit",
                tok,
                {
                    "score": 100,
                    "passed_count": 5,
                    "recommendation": "Strong Hire",
                    "verification_status": "verified",
                    "verified": True,
                    "answers": {
                        "two-sum-3d": {
                            "all_passed": True,
                            "score": 100,
                            "verified": True,
                            "verification_status": "verified",
                            "results": "not-a-list",
                        }
                    },
                },
            ),
            str(mock_att.id),
        )
        self.assertEqual(r_sm.status_code, 200)
        sm_data = json.loads(r_sm.content)["data"]
        self.assertIsNone(sm_data["score"])
        self.assertFalse(sm_data["feedback"]["verified"])
        self.assertEqual(sm_data["feedback"]["verification_status"], "pending_verification")
        self.assertEqual(sm_data["feedback"]["problem_feedback"]["two-sum-3d"]["results"], [])

    # ── 4 & 5. Auth, cross-attempt, rate limit (429), size limits (400) ───────

    def test_04_run_code_and_seeker_mock_run_code_auth_ownership_limits_and_sanitized_503(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att)
        other_att, _other_raw, _ = issue_round_invitation(self.other_candidate, self.other_round_coding)
        empty_att, empty_raw, _ = issue_round_invitation(self.candidate, self.round_coding_empty)
        self._grant_prereqs(empty_att)

        # Unauthenticated -> 401
        self.assertEqual(
            round_views.run_code(
                self._post_tok("/api/v1/test/run-code", None, {"code": "x=1", "language": "python", "slug": "two-sum-3d"})
            ).status_code,
            401,
        )
        # Cross-attempt / cross-candidate / cross-session IDs -> 403
        for forged in (
            {"attempt_id": str(other_att.id)},
            {"candidate_id": str(self.other_candidate.id)},
            {"session_id": str(self.other_session.id)},
        ):
            payload = {"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3d", **forged}
            self.assertEqual(round_views.run_code(self._post_tok("/api/v1/test/run-code", raw, payload)).status_code, 403)

        # Empty round coding_problems rejects arbitrary DB slug -> 403
        self.assertEqual(
            round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    empty_raw,
                    {"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3d"},
                )
            ).status_code,
            403,
        )

        # Input-size enforcement -> 400 (code, custom_input, raw body)
        self.assertEqual(
            round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw,
                    {"code": "a" * (MAX_CODE_CHARS + 1), "language": "python", "slug": "two-sum-3d"},
                )
            ).status_code,
            400,
        )
        self.assertEqual(
            round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw,
                    {
                        "code": "def solve(x): return x",
                        "language": "python",
                        "slug": "two-sum-3d",
                        "custom_input": "x" * (MAX_CUSTOM_INPUT_CHARS + 1),
                    },
                )
            ).status_code,
            400,
        )
        huge_raw_req = self.factory.post(
            "/api/v1/test/run-code",
            data=b'{"code":"' + b"a" * 300_005 + b'"}',
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {raw}",
        )
        self.assertEqual(round_views.run_code(huge_raw_req).status_code, 400)

        # Unsupported language returns 400 without reflecting input.
        r_lang = round_views.run_code(
            self._post_tok(
                "/api/v1/test/run-code",
                raw,
                {"code": "echo 1", "language": "UNSAFE_LANG_XYZ", "slug": "two-sum-3d"},
            )
        )
        self.assertEqual(r_lang.status_code, 400)
        self.assertNotIn("UNSAFE_LANG_XYZ", r_lang.content.decode("utf-8"))

        # Unexpected internal exception returns sanitized 503 (zero path/stack/secret leakage).
        with patch(
            "api.services.piston_sandbox.execute_in_piston",
            side_effect=RuntimeError("boom C:\\secrets\\settings.py API_KEY=sk_live_999"),
        ), _capture_logs("api.views.round_views", logging.WARNING) as view_logs:
            r_boom = round_views.run_code(
                self._post_tok(
                    "/api/v1/test/run-code",
                    raw,
                    {"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3d"},
                )
            )
        self.assertEqual(r_boom.status_code, 503)
        boom_txt = r_boom.content.decode("utf-8")
        self.assertNotIn("sk_live_999", boom_txt)
        self.assertNotIn("settings.py", boom_txt)
        self.assertNotIn("sk_live_999", "\n".join(view_logs))

        # Per-actor rate limit enforces 429 using local sliding window when Redis is down.
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"run": {"stdout": '___TEST_RESULTS___\n{"results":[{"success":true,"output":3}]}\n', "stderr": ""}}
        with patch.dict(os.environ, {"ENABLE_EXTERNAL_CODE_EXECUTION": "true"}), patch(
            "api.services.piston_sandbox.requests.post", return_value=ok_resp
        ), patch(
            "api.services.piston_sandbox.redis_client"
        ) as mock_redis:
            mock_redis.incr.side_effect = RuntimeError("redis down")
            statuses = [
                round_views.run_code(
                    self._post_tok(
                        "/api/v1/test/run-code",
                        raw,
                        {"code": "def solve(x): return 3", "language": "python", "slug": "two-sum-3d"},
                    )
                ).status_code
                for _ in range(11)
            ]
        self.assertEqual(statuses[:10], [200] * 10)
        self.assertEqual(statuses[10], 429)

        # Seeker mock run_code: unauth 401, cross-seeker attempt_id 404, foreign slug 403, submitted 409, oversized 400.
        self.assertEqual(
            round_views.seeker_mock_run_code(
                self._post_jwt("/api/v1/seeker/mock-interview/run-code", None, {"code": "x=1", "language": "python", "slug": "two-sum-3d"})
            ).status_code,
            401,
        )
        tok = _make_seeker_token(self.seeker)
        other_mock = SeekerMockAttempt.objects.create(
            seeker=self.other_seeker, attempt_type="coding", status="in_progress", questions=[{"slug": "two-sum-3d"}]
        )
        my_mock = SeekerMockAttempt.objects.create(
            seeker=self.seeker, attempt_type="coding", status="in_progress", questions=[{"slug": "two-sum-3d"}]
        )
        self.assertEqual(
            round_views.seeker_mock_run_code(
                self._post_jwt(
                    "/api/v1/seeker/mock-interview/run-code",
                    tok,
                    {"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3d", "attempt_id": str(other_mock.id)},
                )
            ).status_code,
            404,
        )
        self.assertEqual(
            round_views.seeker_mock_run_code(
                self._post_jwt(
                    "/api/v1/seeker/mock-interview/run-code",
                    tok,
                    {"code": "def solve(x): return x", "language": "python", "slug": "foreign-3d", "attempt_id": str(my_mock.id)},
                )
            ).status_code,
            403,
        )
        my_mock.status = "submitted"
        my_mock.save(update_fields=["status"])
        self.assertEqual(
            round_views.seeker_mock_run_code(
                self._post_jwt(
                    "/api/v1/seeker/mock-interview/run-code",
                    tok,
                    {"code": "def solve(x): return x", "language": "python", "slug": "two-sum-3d", "attempt_id": str(my_mock.id)},
                )
            ).status_code,
            409,
        )
        # Nonexistent arbitrary slug does NOT trigger DB seeding of fallback problems.
        count_before = CodingProblem.objects.count()
        self.assertEqual(
            round_views.seeker_mock_run_code(
                self._post_jwt(
                    "/api/v1/seeker/mock-interview/run-code",
                    tok,
                    {"code": "def solve(x): return x", "language": "python", "slug": "nonexistent-random-slug"},
                )
            ).status_code,
            404,
        )
        self.assertEqual(CodingProblem.objects.count(), count_before)

    # ── 7. Idempotency & confidentiality across submit_coding / submit_mcq / finalize_interview ─

    def test_05_idempotency_and_confidentiality_intact(self):
        # submit_coding replay/conflict
        att_c, raw_c, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att_c)
        payload_c = {
            "idempotency_key": "ck-3d",
            "submissions": [{"slug": "two-sum-3d", "language": "python", "code": "pass", "all_passed": True}],
        }
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            r1 = round_views.submit_coding(self._post_tok("/api/v1/test/submit-coding", raw_c, payload_c))
            r2 = round_views.submit_coding(self._post_tok("/api/v1/test/submit-coding", raw_c, payload_c))
            r3 = round_views.submit_coding(
                self._post_tok(
                    "/api/v1/test/submit-coding",
                    raw_c,
                    {**payload_c, "submissions": [{"slug": "two-sum-3d", "language": "python", "code": "diff"}]},
                )
            )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(json.loads(r2.content)["data"]["idempotent_replay"])
        self.assertEqual(r3.status_code, 409)

        # submit_mcq replay/conflict + unreleased score hidden
        att_m, raw_m, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att_m.mcq_questions_served = [str(self.q1.id)]
        att_m.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att_m)
        payload_m = {"idempotency_key": "mk-3d", "answers": {str(self.q1.id): "B"}, "score": 100}
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            m1 = round_views.submit_mcq(self._post_tok("/api/v1/test/submit-mcq", raw_m, payload_m))
            m2 = round_views.submit_mcq(self._post_tok("/api/v1/test/submit-mcq", raw_m, payload_m))
            m3 = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw_m, {"idempotency_key": "mk-3d", "answers": {str(self.q1.id): "A"}})
            )
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(m2.status_code, 200)
        self.assertTrue(json.loads(m2.content)["data"]["idempotent_replay"])
        self.assertNotIn("score", json.loads(m1.content)["data"])
        self.assertNotIn("score", json.loads(m2.content)["data"])
        self.assertEqual(m3.status_code, 409)

        # Non-string MCQ answer value does not raise 500.
        self.candidate2 = Candidate.objects.create(
            session=self.session,
            name="Ritu Nair",
            email="ritu@example.com",
            normalized_email="ritu@example.com",
            pipeline_stage="aptitude",
            status="new",
        )
        att_m2, raw_m2, _ = issue_round_invitation(self.candidate2, self.round_mcq)
        att_m2.mcq_questions_served = [str(self.q1.id)]
        att_m2.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att_m2)
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            m_non_str = round_views.submit_mcq(
                self._post_tok("/api/v1/test/submit-mcq", raw_m2, {"answers": {str(self.q1.id): 12345}})
            )
        self.assertEqual(m_non_str.status_code, 200)
        att_m2.refresh_from_db()
        self.assertEqual(att_m2.mcq_score, 0.0)

        # finalize_interview confidentiality intact on fresh + replay
        att_i, raw_i, _ = issue_round_invitation(self.candidate, self.round_interview)
        att_i.interview_transcript = [{"q": "Explain ACID", "a": "Atomicity, Consistency, Isolation, Durability"}]
        att_i.save(update_fields=["interview_transcript"])
        self._grant_prereqs(att_i)
        fake_agent = MagicMock()
        fake_agent.generate_interview_summary.return_value = {
            "overall_score": 88,
            "detailed_summary": "SECRET_SUMMARY_3D",
            "recommendation": "SECRET_REC_3D",
            "hiring_likelihood": "very_high",
        }
        with patch("api.views.round_views.InterviewAgent", return_value=fake_agent), patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            fi1 = round_views.finalize_interview(
                self._post_tok("/api/v1/test/finalize-interview", raw_i, {"idempotency_key": "ik-3d", "status": "evaluated"})
            )
            fi2 = round_views.finalize_interview(
                self._post_tok("/api/v1/test/finalize-interview", raw_i, {"idempotency_key": "ik-3d"})
            )
        for r in (fi1, fi2):
            self.assertEqual(r.status_code, 200)
            txt = r.content.decode("utf-8")
            self.assertNotIn("SECRET_SUMMARY_3D", txt)
            self.assertNotIn("SECRET_REC_3D", txt)
            self.assertNotIn("very_high", txt)
            self.assertNotIn("88", txt)
        att_i.refresh_from_db()
        self.assertEqual(att_i.status, "submitted")

    # ── 8. Removed deprecated/unused imports & sanitized error messages ───────

    def test_06_removed_imports_and_sanitized_error_responses(self):
        rv_path = BACKEND_ROOT / "api" / "views" / "round_views.py"
        tree = ast.parse(rv_path.read_text(encoding="utf-8"))
        imported_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_names.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    imported_names.add(alias.name)
        self.assertNotIn("send_round_score_to_seeker", imported_names)
        self.assertNotIn("subprocess", imported_names)
        self.assertNotIn("tempfile", imported_names)
        self.assertFalse(hasattr(round_views, "send_round_score_to_seeker"))

        # Malformed JSON endpoints return sanitized "Invalid JSON" without parser internals.
        bad_body = b"{bad json"
        r_rounds = round_views.create_session_rounds(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/rounds",
                data=bad_body,
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_rounds.status_code, 400)
        self.assertEqual(json.loads(r_rounds.content)["error"], "Invalid JSON")

        r_qs = round_views.generate_interview_questions(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/rounds/{self.round_interview.id}/generate-questions",
                data=bad_body,
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
            str(self.round_interview.id),
        )
        self.assertEqual(r_qs.status_code, 400)
        self.assertEqual(json.loads(r_qs.content)["error"], "Invalid JSON")

        r_links = round_views.generate_test_links(
            self.factory.post(
                f"/api/v1/sessions/{self.session.id}/generate-test-links",
                data=bad_body,
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session.id),
        )
        self.assertEqual(r_links.status_code, 400)
        self.assertEqual(json.loads(r_links.content)["error"], "Invalid JSON")

        # transcribe_audio, upload_question_paper, and save_mock_progress never return str(e).
        att_i, raw_i, _ = issue_round_invitation(self.candidate, self.round_interview)
        self._grant_prereqs(att_i)
        from django.core.files.uploadedfile import SimpleUploadedFile

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_fake"}), patch(
            "api.views.round_views.OpenAI", side_effect=RuntimeError("GROQ_SECRET_ERR_42")
        ), _capture_logs("api.views.round_views", logging.ERROR) as tr_logs:
            r_tr = round_views.transcribe_audio(
                self.factory.post(
                    "/api/v1/test/transcribe-audio",
                    data={"audio": SimpleUploadedFile("clip.webm", b"webm", content_type="audio/webm")},
                    HTTP_AUTHORIZATION=f"Bearer {raw_i}",
                )
            )
        self.assertEqual(r_tr.status_code, 500)
        self.assertNotIn("GROQ_SECRET_ERR_42", r_tr.content.decode("utf-8"))
        self.assertNotIn("GROQ_SECRET_ERR_42", "\n".join(tr_logs))

        fake_parser = MagicMock()
        fake_parser.extract_and_parse.side_effect = RuntimeError("PARSER_TRACE_PATH=/srv/app/secret.py")
        prev_parser = sys.modules.get("agents.mcq_paper_parser_agent")
        fake_parser_mod = MagicMock(MCQPaperParserAgent=MagicMock(return_value=fake_parser))
        sys.modules["agents.mcq_paper_parser_agent"] = fake_parser_mod
        try:
            with _capture_logs("api.views.round_views", logging.ERROR) as up_logs:
                r_up = round_views.upload_question_paper(
                    self.factory.post(
                        "/api/v1/sessions/upload-question-paper",
                        data={"file": SimpleUploadedFile("paper.txt", b"Q1", content_type="text/plain")},
                        HTTP_X_API_KEY=self.api_key.secret_key,
                    )
                )
        finally:
            if prev_parser is None:
                sys.modules.pop("agents.mcq_paper_parser_agent", None)
            else:
                sys.modules["agents.mcq_paper_parser_agent"] = prev_parser
        self.assertEqual(r_up.status_code, 500)
        self.assertNotIn("PARSER_TRACE_PATH", r_up.content.decode("utf-8"))
        self.assertNotIn("/srv/app", r_up.content.decode("utf-8"))
        self.assertNotIn("PARSER_TRACE_PATH", "\n".join(up_logs))

        tok = _make_seeker_token(self.seeker)
        mock_att = SeekerMockAttempt.objects.create(
            seeker=self.seeker, attempt_type="coding", status="in_progress", questions=[{"slug": "two-sum-3d"}]
        )
        with patch.object(SeekerMockAttempt, "save", side_effect=RuntimeError("DB_INTERNAL_ERR_88")), _capture_logs(
            "api.views.round_views", logging.WARNING
        ) as prog_logs:
            r_prog = round_views.save_mock_progress(
                self._post_jwt(
                    f"/api/v1/seeker/mock-interview/{mock_att.id}/progress",
                    tok,
                    {"answers": {"two-sum-3d": "pass"}},
                ),
                str(mock_att.id),
            )
        self.assertEqual(r_prog.status_code, 400)
        self.assertNotIn("DB_INTERNAL_ERR_88", r_prog.content.decode("utf-8"))
        self.assertNotIn("DB_INTERNAL_ERR_88", "\n".join(prog_logs))
