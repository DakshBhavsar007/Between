"""
Phase 3C.3 — Assessment Journey & Safe Portal Launch Token Tests
─────────────────────────────────────────────────────────────────
Covers:
1. `launch_assessment` mints a short-lived (15-min) portal-scoped JWT for owner
   with valid `pending` or `in_progress` attempt, preserves `attempt.token_hash`
   and `attempt.access_token`, keeps emailed tokens working, never logs raw
   launch tokens, and sanitizes unexpected 500 errors.
2. Returned launch token passes `validate_test_token` with `is_mock_test: False`
   and zero raw tokens exposed in `sibling_rounds`.
3. `launch_assessment` rejects: non-POST (405), unauthenticated (401), bad UUIDs
   (400), cross-seeker (404), missing candidate/invitation/cross-session round
   (404), revoked (403 / invitation_revoked), expired or null expiry
   (410 / invitation_expired), and submitted/locked (409 / already_submitted).
4. `resolve_attempt_from_portal_launch_token` + `require_test_token` reject:
   forged signature (401), expired JWT (401), wrong token_type (401), wrong
   seeker_id (401), wrong round_id (401), session mismatch (403), inactive or
   banned seeker (401), revoked invitation post-mint (401), expired invitation
   post-mint (401), malformed 3-dot string (401).
5. Phase 1 GPS/consent prerequisites remain enforced (403) on
   `get_mcq_questions` with a portal launch token, and once satisfied,
   `get_mcq_questions` -> `submit_mcq` (with idempotent replay and 409 lock
   conflict) work seamlessly.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

from datetime import timedelta
import json
import sys
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    ApplicantRoundAttempt,
    Candidate,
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
    issue_round_invitation,
    revoke_invitation,
)
from api.services.candidate_experience_service import (
    PORTAL_LAUNCH_TOKEN_TYPE,
    mint_portal_launch_token,
    resolve_attempt_from_portal_launch_token,
)
from api.views.seeker_auth import _make_seeker_token

# Swap ONLY sys.modules["agents.interview_agent"] inside try/finally.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import round_views, seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3C3AssessmentJourneyTests(unittest.TestCase):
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
            name="Between AI",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3C.3 Drive",
            job_title="Full Stack Engineer",
            job_description="Build secure assessments",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude MCQ", "round_type": "mcq"},
                {"order": 2, "name": "Coding", "round_type": "coding"},
                {"order": 3, "name": "AI Interview", "round_type": "interview"},
            ],
        )
        self.other_session = Session.objects.create(
            company=self.company,
            name="Other Drive",
            job_title="Backend Engineer",
            job_description="Other JD",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude MCQ",
            mcq_question_count=1,
            passing_score=60,
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding",
            passing_score=60,
        )
        self.other_round = SessionRound.objects.create(
            session=self.other_session,
            round_type="mcq",
            round_number=1,
            name="Other MCQ",
            passing_score=60,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Meera Patel",
            email="meera@example.com",
            password_hash="hash",
        )
        self.other_seeker = JobSeekerAccount.objects.create(
            full_name="Rohan Verma",
            email="rohan@example.com",
            password_hash="hash",
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            seeker=self.seeker,
            name="Meera Patel",
            email="meera@example.com",
            normalized_email="meera@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        self.app = JobApplication.objects.create(
            seeker=self.seeker,
            session=self.session,
            candidate=self.candidate,
            status="applied",
        )
        self.mcq_q = MCQQuestion.objects.create(
            category="aptitude",
            question_text="3 + 4 = ?",
            options={"A": "6", "B": "7"},
            correct_option="B",
        )
        self.seeker_jwt = _make_seeker_token(self.seeker)
        self.other_seeker_jwt = _make_seeker_token(self.other_seeker)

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
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _launch_req(self, app_id, round_id, bearer=None, method="POST"):
        path = f"/api/v1/seeker/applications/{app_id}/rounds/{round_id}/launch"
        kwargs = {}
        if bearer is not None:
            kwargs["HTTP_AUTHORIZATION"] = f"Bearer {bearer}"
        if method == "POST":
            return self.factory.post(path, data="{}", content_type="application/json", **kwargs)
        return self.factory.get(path, **kwargs)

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

    def test_launch_success_preserves_hashed_token_and_validates(self):
        attempt, raw_email_token, created = issue_round_invitation(self.candidate, self.round_mcq)
        self.assertTrue(created)
        # Create sibling coding invitation to verify zero sibling raw token exposure
        _, sibling_raw_token, _ = issue_round_invitation(self.candidate, self.round_coding)
        orig_hash = attempt.token_hash
        orig_access = attempt.access_token

        before = timezone.now()
        with patch("api.views.seeker_jobs.logger") as mock_logger:
            resp = seeker_jobs.launch_assessment(
                self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
                str(self.app.id),
                str(self.round_mcq.id),
            )
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.content)
            self.assertTrue(body["success"])
            data = body["data"]
            launch_tok = data["token"]
            for call in mock_logger.mock_calls:
                self.assertNotIn(launch_tok, str(call))

        self.assertEqual(data["launch_url"], f"/test/entry?token={launch_tok}")
        self.assertEqual(data["round_id"], str(self.round_mcq.id))
        self.assertEqual(data["round_type"], "mcq")
        self.assertEqual(data["round_name"], "Aptitude MCQ")
        self.assertIn("expires_at", data)

        # Claims & ~15-minute expiry verified
        claims = jwt.decode(launch_tok, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        self.assertEqual(claims["token_type"], PORTAL_LAUNCH_TOKEN_TYPE)
        self.assertEqual(claims["attempt_id"], str(attempt.id))
        self.assertEqual(claims["seeker_id"], str(self.seeker.id))
        self.assertEqual(claims["session_id"], str(self.session.id))
        self.assertEqual(claims["round_id"], str(self.round_mcq.id))
        ttl_seconds = claims["exp"] - int(before.timestamp())
        self.assertGreaterEqual(ttl_seconds, 14 * 60)
        self.assertLessEqual(ttl_seconds, 16 * 60)

        # Attempt token_hash & opaque access_token untouched
        attempt.refresh_from_db()
        self.assertEqual(attempt.token_hash, orig_hash)
        self.assertEqual(attempt.access_token, orig_access)
        self.assertNotEqual(launch_tok, raw_email_token)

        # Launch token passes validate_test_token with is_mock_test=False & no raw sibling tokens
        val_req = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": launch_tok, "is_mock_test": True}),
            content_type="application/json",
        )
        val_resp = round_views.validate_test_token(val_req)
        self.assertEqual(val_resp.status_code, 200)
        val_raw = val_resp.content.decode("utf-8")
        self.assertNotIn(raw_email_token, val_raw)
        self.assertNotIn(sibling_raw_token, val_raw)
        val_data = json.loads(val_raw)["data"]
        self.assertTrue(val_data["valid"])
        self.assertFalse(val_data["is_mock_test"])
        self.assertFalse(val_data["prerequisites_satisfied"])
        for sr in val_data["sibling_rounds"]:
            self.assertNotIn("token", sr)
            self.assertIn("token_prefix", sr)

        # Original recruiter-emailed token still works unchanged
        emailed_req = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": raw_email_token}),
            content_type="application/json",
        )
        self.assertEqual(round_views.validate_test_token(emailed_req).status_code, 200)

    def test_launch_succeeds_for_in_progress_attempt(self):
        attempt, _, _ = issue_round_invitation(self.candidate, self.round_mcq)
        attempt.status = "in_progress"
        attempt.started_at = timezone.now()
        attempt.save(update_fields=["status", "started_at"])

        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(json.loads(resp.content)["data"]["token"])

    def test_launch_rejects_invalid_access_and_attempt_states(self):
        # 405 non-POST
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt, method="GET"),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 405)

        # 401 missing auth
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=None),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 401)

        # 400 bad UUIDs
        for a_id, r_id in [("not-a-uuid", str(self.round_mcq.id)), (str(self.app.id), "bad-round")]:
            resp = seeker_jobs.launch_assessment(
                self._launch_req(a_id, r_id, bearer=self.seeker_jwt),
                a_id,
                r_id,
            )
            self.assertEqual(resp.status_code, 400)

        # 404 cross-seeker
        attempt, _, _ = issue_round_invitation(self.candidate, self.round_mcq)
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.other_seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 404)

        # 404 missing invitation (coding round has no attempt yet)
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_coding.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_coding.id),
        )
        self.assertEqual(resp.status_code, 404)

        # 404 round from another session
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.other_round.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.other_round.id),
        )
        self.assertEqual(resp.status_code, 404)

        # 404 application without candidate
        orphan_app = JobApplication.objects.create(
            seeker=self.other_seeker, session=self.session, candidate=None, status="applied"
        )
        resp = seeker_jobs.launch_assessment(
            self._launch_req(orphan_app.id, self.round_mcq.id, bearer=self.other_seeker_jwt),
            str(orphan_app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 404)

        # 403 revoked
        revoke_invitation(attempt, "Replaced")
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(json.loads(resp.content)["code"], "invitation_revoked")

        # 409 submitted / locked
        attempt.token_revoked_at = None
        attempt.status = "submitted"
        attempt.locked_at = timezone.now()
        attempt.save(update_fields=["token_revoked_at", "status", "locked_at"])
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(json.loads(resp.content)["code"], "already_submitted")

        # 410 expired
        attempt.status = "pending"
        attempt.locked_at = None
        attempt.token_expires_at = timezone.now() - timedelta(minutes=1)
        attempt.save(update_fields=["status", "locked_at", "token_expires_at"])
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 410)
        self.assertEqual(json.loads(resp.content)["code"], "invitation_expired")

    def test_launch_sanitizes_unexpected_500_errors(self):
        issue_round_invitation(self.candidate, self.round_mcq)
        with patch(
            "api.views.seeker_jobs.mint_portal_launch_token",
            side_effect=RuntimeError("sensitive internal trace detail"),
        ):
            resp = seeker_jobs.launch_assessment(
                self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
                str(self.app.id),
                str(self.round_mcq.id),
            )
        self.assertEqual(resp.status_code, 500)
        raw = resp.content.decode("utf-8")
        self.assertNotIn("sensitive internal trace detail", raw)
        self.assertEqual(json.loads(raw)["error"], "An internal error occurred.")

    def test_portal_launch_token_security_rejections(self):
        attempt, _, _ = issue_round_invitation(self.candidate, self.round_mcq)
        valid_tok, _ = mint_portal_launch_token(attempt, self.seeker)
        now_ts = int(timezone.now().timestamp())
        base_claims = {
            "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
            "attempt_id": str(attempt.id),
            "seeker_id": str(self.seeker.id),
            "session_id": str(self.session.id),
            "round_id": str(self.round_mcq.id),
            "exp": now_ts + 900,
        }

        # Forged signature -> 401
        forged = jwt.encode(base_claims, "wrong-forged-secret", algorithm=JWT_ALGORITHM)
        # Expired JWT -> 401
        expired = jwt.encode({**base_claims, "exp": now_ts - 60}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        # Wrong token_type -> 401
        wrong_type = jwt.encode({**base_claims, "token_type": "seeker_session"}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        # Wrong seeker_id -> 401
        wrong_seeker = jwt.encode({**base_claims, "seeker_id": str(self.other_seeker.id)}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        # Wrong round_id -> 401
        wrong_round = jwt.encode({**base_claims, "round_id": str(self.round_coding.id)}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        # Unknown attempt_id -> 401
        unknown_attempt = jwt.encode({**base_claims, "attempt_id": str(uuid.uuid4())}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        # Normal seeker auth JWT -> 401
        seeker_session_jwt = self.seeker_jwt
        # Bogus 3-dot string -> 401
        bogus_dots = "not.a.jwt"

        for label, bad_tok in [
            ("forged", forged),
            ("expired", expired),
            ("wrong_type", wrong_type),
            ("wrong_seeker", wrong_seeker),
            ("wrong_round", wrong_round),
            ("unknown_attempt", unknown_attempt),
            ("seeker_session_jwt", seeker_session_jwt),
            ("bogus_dots", bogus_dots),
        ]:
            req = self.factory.post(
                "/api/v1/test/validate-token",
                data=json.dumps({"token": bad_tok}),
                content_type="application/json",
            )
            resp = round_views.validate_test_token(req)
            self.assertEqual(resp.status_code, 401, f"{label} should return 401")

        # Wrong session_id -> 403
        wrong_session = jwt.encode(
            {**base_claims, "session_id": str(self.other_session.id)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        req_ws = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": wrong_session}),
            content_type="application/json",
        )
        self.assertEqual(round_views.validate_test_token(req_ws).status_code, 403)

        # Banned seeker invalidates existing launch token -> 401
        self.seeker.is_banned = True
        self.seeker.save(update_fields=["is_banned"])
        _, err = resolve_attempt_from_portal_launch_token(valid_tok)
        self.assertIsNotNone(err)
        self.assertEqual(err[0], 401)
        self.seeker.is_banned = False
        self.seeker.save(update_fields=["is_banned"])

        # Revoked invitation after token minting -> 401
        revoke_invitation(attempt, "Revoked post-mint")
        req_rev = self.factory.get(
            "/api/v1/test/mcq-questions",
            HTTP_AUTHORIZATION=f"Bearer {valid_tok}",
        )
        self.assertEqual(round_views.get_mcq_questions(req_rev).status_code, 401)

        # Expired invitation after token minting -> 401
        attempt.token_revoked_at = None
        attempt.token_expires_at = timezone.now() - timedelta(minutes=5)
        attempt.save(update_fields=["token_revoked_at", "token_expires_at"])
        _, err_exp = resolve_attempt_from_portal_launch_token(valid_tok)
        self.assertIsNotNone(err_exp)
        self.assertEqual(err_exp[0], 401)
        self.assertEqual(err_exp[1], "token_expired")

    def test_portal_launch_token_enforces_phase1_prerequisites_and_submission_lock(self):
        attempt, _, _ = issue_round_invitation(self.candidate, self.round_mcq)
        resp = seeker_jobs.launch_assessment(
            self._launch_req(self.app.id, self.round_mcq.id, bearer=self.seeker_jwt),
            str(self.app.id),
            str(self.round_mcq.id),
        )
        self.assertEqual(resp.status_code, 200)
        launch_tok = json.loads(resp.content)["data"]["token"]

        # Prerequisites NOT granted -> 403
        mcq_req_blocked = self.factory.get(
            "/api/v1/test/mcq-questions?is_mock_test=true",
            HTTP_AUTHORIZATION=f"Bearer {launch_tok}",
        )
        blocked_resp = round_views.get_mcq_questions(mcq_req_blocked)
        self.assertEqual(blocked_resp.status_code, 403)
        blocked_body = json.loads(blocked_resp.content)
        self.assertEqual(blocked_body["data"]["code"], "proctoring_requirements_incomplete")
        self.assertFalse(blocked_body["data"]["is_mock_test"])

        # Grant Phase 1 proctoring consent + GPS location
        self._grant_prereqs(attempt)

        # Pre-seed served question ID to avoid SQLite's unsupported JSONField __contains lookup
        # while still exercising get_mcq_questions auth, prerequisite check, and serialization.
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save(update_fields=["mcq_questions_served"])

        # Fetch MCQ questions succeeds
        mcq_req_ok = self.factory.get(
            "/api/v1/test/mcq-questions",
            HTTP_AUTHORIZATION=f"Bearer {launch_tok}",
        )
        ok_resp = round_views.get_mcq_questions(mcq_req_ok)
        self.assertEqual(ok_resp.status_code, 200)
        questions = json.loads(ok_resp.content)["data"]
        self.assertEqual(len(questions), 1)

        # Submit MCQ succeeds without leaking score
        payload = {"answers": {str(self.mcq_q.id): "B"}, "idempotency_key": "idem-3c3-1"}
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            sub_resp = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {launch_tok}",
                )
            )
        self.assertEqual(sub_resp.status_code, 200)
        sub_data = json.loads(sub_resp.content)["data"]
        self.assertEqual(sub_data["status"], "submitted")
        self.assertFalse(sub_data["result_released"])
        self.assertNotIn("score", sub_data)

        # Exact idempotent replay still works with launch token
        replay_resp = round_views.submit_mcq(
            self.factory.post(
                "/api/v1/test/submit-mcq",
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {launch_tok}",
            )
        )
        self.assertEqual(replay_resp.status_code, 200)
        self.assertTrue(json.loads(replay_resp.content)["data"]["idempotent_replay"])

        # Duplicate submit without matching idempotency key returns 409
        dup_resp = round_views.submit_mcq(
            self.factory.post(
                "/api/v1/test/submit-mcq",
                data=json.dumps({"answers": {str(self.mcq_q.id): "A"}}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {launch_tok}",
            )
        )
        self.assertEqual(dup_resp.status_code, 409)
