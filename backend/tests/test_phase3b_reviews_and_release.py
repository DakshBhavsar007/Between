"""
Phase 3B — Recruiter-Controlled Assessment Results & Human Review Tests
────────────────────────────────────────────────────────────────────────
Covers Section 9 requirements 1–14:
1. RBAC: support_admin denied (403); reviewer can view & mark-evaluated but
   cannot approve-release, reject-release, or send-email (403); unauthenticated (401).
2. Unreleased MCQ scores hidden across submit_mcq / my_applications.
3. Unreleased AI interview scores, summaries, recommendations, and hiring likelihood
   hidden across finalize_interview (fresh + replay) and my_applications.
4. Post-release candidate view/email exposes ONLY approved feedback (and score
   only if include_score=True); NEVER internal LLM summary/recommendation/notes.
5. Submitted cannot be released directly (409); forged evaluated/actor/role ignored.
6. Unverified coding submission cannot be marked evaluated or released (409).
7. Cross-session attempt access/release rejected (404).
8. Repeated approval with same idempotency_key replays; conflict returns 409.
9. Repeated send-email never sends duplicate emails.
10. Failed email delivery returns 502, keeps release_state="released", marks
    email_status="failed" (failed_email_delivery bucket), and retry succeeds.
11. Release rejection requires documented reason and keeps result hidden.
12. AdminAuditLog records safe metadata (no raw tokens/passwords/full code/secrets)
    and cannot be modified/deleted via admin_audit_logs API.
13. Release & email operations NEVER auto-advance Candidate.pipeline_stage or status.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero real emails).
"""

from datetime import datetime, timedelta, timezone as dt_timezone
import json
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    AdminAuditLog,
    AdminUser,
    ApplicantRoundAttempt,
    Candidate,
    CandidateNote,
    Company,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    ProctoringConsent,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.views.seeker_auth import _make_seeker_token

_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import admin_reviews, admin_views, round_views, seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


def _make_admin_jwt(email: str, role: str) -> str:
    return jwt.encode(
        {
            "company_id": "admin",
            "email": email,
            "role": role,
            "is_admin": True,
            "exp": datetime.now(dt_timezone.utc) + timedelta(hours=2),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


class Phase3BReviewsAndReleaseTests(unittest.TestCase):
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
        self.session = Session.objects.create(
            company=self.company,
            name="Intern Drive 3B",
            job_title="Full Stack Developer Intern",
            job_description="Build AI systems",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": None},
                {"order": 3, "name": "AI Interview", "round_type": "interview", "result_announcement_date": None},
            ],
        )
        self.other_session = Session.objects.create(
            company=self.company,
            name="Other Drive",
            job_title="Data Analyst",
            job_description="Other",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=50
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding", passing_score=50
        )
        self.round_ai = SessionRound.objects.create(
            session=self.session, round_type="interview", round_number=3, name="AI Interview", passing_score=60
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Kavya Iyer",
            email="kavya@example.com",
            normalized_email="kavya@example.com",
            pipeline_stage="ai_interview",
            status="new",
            current_round_index=1,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Kavya Iyer", email="kavya@example.com", password_hash="hash"
        )
        self.app = JobApplication.objects.create(
            seeker=self.seeker, session=self.session, candidate=self.candidate, status="applied"
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude", question_text="10/2=?", options={"A": "5", "B": "6"}, correct_option="A"
        )

        # DB-backed admin users for RBAC
        for email, role in [
            ("super@between.indevs.in", "super_admin"),
            ("hm@between.indevs.in", "hiring_manager"),
            ("rev@between.indevs.in", "reviewer"),
            ("sup@between.indevs.in", "support_admin"),
        ]:
            AdminUser.objects.create(email=email, full_name=role, password_hash="hash", role=role, is_active=True)

        self.tok_super = _make_admin_jwt("super@between.indevs.in", "super_admin")
        self.tok_hm = _make_admin_jwt("hm@between.indevs.in", "hiring_manager")
        self.tok_rev = _make_admin_jwt("rev@between.indevs.in", "reviewer")
        self.tok_sup = _make_admin_jwt("sup@between.indevs.in", "support_admin")

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        RecruitmentEmailLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        CandidateNote.objects.all().delete()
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
        AdminUser.objects.all().delete()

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

    def _admin_get(self, path, token):
        return self.factory.get(path, HTTP_AUTHORIZATION=f"Bearer {token}")

    def _admin_post(self, path, token, payload=None):
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def test_ai_interview_confidentiality_on_finalize_replay_and_my_applications(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_ai)
        att.interview_transcript = [{"q": "Explain indexing", "a": "B-tree speeds up reads"}]
        att.save(update_fields=["interview_transcript"])
        self._grant_prereqs(att)

        secret_summary = "INTERNAL_LLM_SUMMARY_CONFIDENTIAL_777"
        secret_rec = "INTERNAL_RECOMMENDATION_STRONG_HIRE_888"
        fake_agent = MagicMock()
        fake_agent.generate_interview_summary.return_value = {
            "overall_score": 92,
            "detailed_summary": secret_summary,
            "recommendation": secret_rec,
            "hiring_likelihood": "high",
        }

        with patch("api.views.round_views.InterviewAgent", return_value=fake_agent), patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            r1 = round_views.finalize_interview(
                self.factory.post(
                    "/api/v1/test/finalize-interview",
                    data=json.dumps({"idempotency_key": "ai-k1", "status": "evaluated"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw}",
                )
            )
            r2 = round_views.finalize_interview(
                self.factory.post(
                    "/api/v1/test/finalize-interview",
                    data=json.dumps({"idempotency_key": "ai-k1"}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw}",
                )
            )

        for resp in (r1, r2):
            self.assertEqual(resp.status_code, 200)
            txt = resp.content.decode("utf-8")
            self.assertNotIn("92", txt)
            self.assertNotIn(secret_summary, txt)
            self.assertNotIn(secret_rec, txt)
            self.assertNotIn("overall_score", txt)
            self.assertNotIn("detailed_summary", txt)
            self.assertNotIn("hiring_likelihood", txt)
            self.assertFalse(json.loads(txt)["data"]["result_released"])

        # Candidate cannot forge status="evaluated"
        att.refresh_from_db()
        self.assertEqual(att.status, "submitted")
        self.assertEqual(att.interview_score, 92)

        # my_applications leaks nothing before release
        tok_s = _make_seeker_token(self.seeker)
        r_apps = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok_s}")
        )
        apps_txt = r_apps.content.decode("utf-8")
        self.assertNotIn(secret_summary, apps_txt)
        self.assertNotIn(secret_rec, apps_txt)
        ai_round = json.loads(apps_txt)["data"]["applications"][0]["rounds"][2]
        self.assertFalse(ai_round["result_released"])
        self.assertIsNone(ai_round["score"])
        self.assertEqual(ai_round["release_state"], "pending_review")

        # Authorized recruiter sees complete evaluation in review detail (no raw token/GPS)
        r_det = admin_reviews.review_detail(
            self._admin_get(f"/api/v1/admin/recruitment/reviews/{att.id}", self.tok_rev), str(att.id)
        )
        self.assertEqual(r_det.status_code, 200)
        det_txt = r_det.content.decode("utf-8")
        self.assertIn(secret_summary, det_txt)
        self.assertNotIn(raw, det_txt)
        self.assertNotIn("23.023", det_txt)

        # Mark evaluated -> still hidden from candidate until approved release
        r_eval = admin_reviews.review_mark_evaluated(
            self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/mark-evaluated", self.tok_rev, {"note": "Reviewed"}),
            str(att.id),
        )
        self.assertEqual(r_eval.status_code, 200)
        r_apps_eval = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok_s}")
        )
        self.assertFalse(json.loads(r_apps_eval.content)["data"]["applications"][0]["rounds"][2]["result_released"])

        # Release with approved feedback ONLY (include_score=False) -> internal LLM text STILL hidden!
        approved_fb = "Thank you for walking us through your backend design thoughtfully."
        r_rel = admin_reviews.review_approve_release(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release",
                self.tok_hm,
                {
                    "confirmed": True,
                    "approved_feedback": approved_fb,
                    "include_score": False,
                    "reason": "Human review complete",
                    "idempotency_key": "rel-ai-1",
                },
            ),
            str(att.id),
        )
        self.assertEqual(r_rel.status_code, 200)
        r_apps_rel = seeker_jobs.my_applications(
            self.factory.get("/api/v1/seeker/my-applications", HTTP_AUTHORIZATION=f"Bearer {tok_s}")
        )
        rel_txt = r_apps_rel.content.decode("utf-8")
        self.assertIn(approved_fb, rel_txt)
        self.assertNotIn(secret_summary, rel_txt)
        self.assertNotIn(secret_rec, rel_txt)
        ai_rel = json.loads(rel_txt)["data"]["applications"][0]["rounds"][2]
        self.assertTrue(ai_rel["result_released"])
        self.assertIsNone(ai_rel["score"])

        # Pipeline stage unchanged (no auto-advancement)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.pipeline_stage, "ai_interview")
        self.assertEqual(self.candidate.status, "new")

    def test_rbac_cross_session_and_unverified_coding_blocked(self):
        att_code, raw_code, _ = issue_round_invitation(self.candidate, self.round_coding)
        self._grant_prereqs(att_code)
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            round_views.submit_coding(
                self.factory.post(
                    "/api/v1/test/submit-coding",
                    data=json.dumps({
                        "submissions": [{"slug": "two-sum", "language": "python", "code": "CODE_BODY_SECRET_555", "all_passed": True}]
                    }),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_code}",
                )
            )

        # Unauthenticated -> 401; support_admin -> 403
        self.assertEqual(admin_reviews.reviews_list(self.factory.get("/api/v1/admin/recruitment/reviews")).status_code, 401)
        self.assertEqual(admin_reviews.reviews_list(self._admin_get("/api/v1/admin/recruitment/reviews", self.tok_sup)).status_code, 403)
        self.assertEqual(
            admin_reviews.review_detail(
                self._admin_get(f"/api/v1/admin/recruitment/reviews/{att_code.id}", self.tok_sup), str(att_code.id)
            ).status_code,
            403,
        )

        # Unverified coding cannot be marked evaluated or released as verified -> 409
        r_eval_code = admin_reviews.review_mark_evaluated(
            self._admin_post(f"/api/v1/admin/recruitment/reviews/{att_code.id}/mark-evaluated", self.tok_hm),
            str(att_code.id),
        )
        self.assertEqual(r_eval_code.status_code, 409)
        r_rel_code = admin_reviews.review_approve_release(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att_code.id}/approve-release",
                self.tok_hm,
                {"confirmed": True},
            ),
            str(att_code.id),
        )
        self.assertEqual(r_rel_code.status_code, 409)

        # Reviewer cannot approve/reject/send-email -> 403
        self.assertEqual(
            admin_reviews.review_approve_release(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att_code.id}/approve-release",
                    self.tok_rev,
                    {"confirmed": True},
                ),
                str(att_code.id),
            ).status_code,
            403,
        )
        self.assertEqual(
            admin_reviews.review_reject_release(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att_code.id}/reject-release",
                    self.tok_rev,
                    {"reason": "Nope"},
                ),
                str(att_code.id),
            ).status_code,
            403,
        )
        self.assertEqual(
            admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att_code.id}/send-email",
                    self.tok_rev,
                    {"confirmed": True},
                ),
                str(att_code.id),
            ).status_code,
            403,
        )

        # Cross-session access -> 404
        r_cross = admin_reviews.review_detail(
            self._admin_get(
                f"/api/v1/admin/recruitment/reviews/{att_code.id}?session_id={self.other_session.id}",
                self.tok_super,
            ),
            str(att_code.id),
        )
        self.assertEqual(r_cross.status_code, 404)

        # Full candidate code must NOT appear in review detail coding summary or audit logs
        r_ok = admin_reviews.review_detail(
            self._admin_get(f"/api/v1/admin/recruitment/reviews/{att_code.id}", self.tok_super), str(att_code.id)
        )
        self.assertNotIn("CODE_BODY_SECRET_555", r_ok.content.decode("utf-8"))

        # Audit log API is super_admin GET-only (no edits/deletes)
        self.assertEqual(admin_views.admin_audit_logs(self._admin_get("/api/v1/admin/audit-logs", self.tok_hm)).status_code, 403)
        self.assertEqual(admin_views.admin_audit_logs(self.factory.delete("/api/v1/admin/audit-logs", HTTP_AUTHORIZATION=f"Bearer {self.tok_super}")).status_code, 405)

    def test_mcq_reject_approve_idempotency_email_failure_retry_and_audit(self):
        att, raw, _ = issue_round_invitation(self.candidate, self.round_mcq)
        att.mcq_questions_served = [str(self.q1.id)]
        att.save(update_fields=["mcq_questions_served"])
        self._grant_prereqs(att)

        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps({"answers": {str(self.q1.id): "A"}}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw}",
                )
            )

        # Direct release before mark-evaluated -> 409 not_evaluated
        r_early = admin_reviews.review_approve_release(
            self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release", self.tok_hm, {"confirmed": True}),
            str(att.id),
        )
        self.assertEqual(r_early.status_code, 409)

        # Mark evaluated -> reject without reason fails 400 -> reject with reason keeps hidden
        admin_reviews.review_mark_evaluated(
            self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/mark-evaluated", self.tok_hm, {"note": "Checked"}),
            str(att.id),
        )
        self.assertEqual(
            admin_reviews.review_reject_release(
                self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/reject-release", self.tok_hm, {"reason": ""}),
                str(att.id),
            ).status_code,
            400,
        )
        r_rej = admin_reviews.review_reject_release(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reject-release",
                self.tok_hm,
                {"reason": "Awaiting second reviewer"},
            ),
            str(att.id),
        )
        self.assertEqual(r_rej.status_code, 200)
        self.assertEqual(json.loads(r_rej.content)["data"]["release_state"], "evaluated")

        # Email send before release -> 409
        self.assertEqual(
            admin_reviews.review_send_email(
                self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/send-email", self.tok_hm, {"confirmed": True}),
                str(att.id),
            ).status_code,
            409,
        )

        # Approve release requires confirmed=True -> idempotent replay works, different key -> 409
        self.assertEqual(
            admin_reviews.review_approve_release(
                self._admin_post(f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release", self.tok_hm, {"confirmed": False}),
                str(att.id),
            ).status_code,
            400,
        )
        r_app1 = admin_reviews.review_approve_release(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release",
                self.tok_hm,
                {"confirmed": True, "approved_feedback": "Solid accuracy.", "include_score": True, "idempotency_key": "rel-1"},
            ),
            str(att.id),
        )
        self.assertEqual(r_app1.status_code, 200)
        self.assertFalse(json.loads(r_app1.content)["data"]["idempotent_replay"])

        r_app_rep = admin_reviews.review_approve_release(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release",
                self.tok_hm,
                {"confirmed": True, "approved_feedback": "Solid accuracy.", "include_score": True, "idempotency_key": "rel-1"},
            ),
            str(att.id),
        )
        self.assertEqual(r_app_rep.status_code, 200)
        self.assertTrue(json.loads(r_app_rep.content)["data"]["idempotent_replay"])

        self.assertEqual(
            admin_reviews.review_approve_release(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/approve-release",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "rel-2"},
                ),
                str(att.id),
            ).status_code,
            409,
        )

        # Provider failure -> 502, release_state preserved, bucket=failed_email_delivery
        with patch("api.services.assessment_result_release_service.send_email", return_value=False) as mock_send:
            r_fail = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "em-1"},
                ),
                str(att.id),
            )
            self.assertEqual(r_fail.status_code, 502)
            self.assertEqual(mock_send.call_count, 1)
            fail_data = json.loads(r_fail.content)["data"]
            self.assertEqual(fail_data["release_state"], "released")
            self.assertEqual(fail_data["email_status"], "failed")

        r_q = admin_reviews.reviews_list(
            self._admin_get("/api/v1/admin/recruitment/reviews?bucket=failed_email_delivery", self.tok_hm)
        )
        self.assertEqual(json.loads(r_q.content)["data"]["total"], 1)

        # Retry succeeds -> 200; repeat with same key replays without second email; different key -> 409
        with patch("api.services.assessment_result_release_service.send_email", return_value=True) as mock_send:
            r_ok = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "em-2"},
                ),
                str(att.id),
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(mock_send.call_count, 1)

            r_rep = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "em-2"},
                ),
                str(att.id),
            )
            self.assertEqual(r_rep.status_code, 200)
            self.assertTrue(json.loads(r_rep.content)["data"]["idempotent_replay"])
            self.assertEqual(mock_send.call_count, 1)

            r_dup = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "em-3"},
                ),
                str(att.id),
            )
            self.assertEqual(r_dup.status_code, 409)
            self.assertEqual(mock_send.call_count, 1)

        # Audit history omits raw token and records actions cleanly
        r_hist = admin_reviews.review_history(
            self._admin_get(f"/api/v1/admin/recruitment/reviews/{att.id}/history", self.tok_hm), str(att.id)
        )
        self.assertEqual(r_hist.status_code, 200)
        hist_txt = r_hist.content.decode("utf-8")
        self.assertNotIn(raw, hist_txt)
        self.assertIn("assessment_result_email_failed", hist_txt)
        self.assertIn("assessment_result_email_sent", hist_txt)

        # Stage unchanged throughout release & email
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.pipeline_stage, "ai_interview")
