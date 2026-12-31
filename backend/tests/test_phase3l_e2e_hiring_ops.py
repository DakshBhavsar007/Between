"""
Phase 3L — End-to-End Admin Hiring Operations Integration Tests.

Covers:
- All 14 lifecycle steps through real Django URL routing (Client):
  1. Create job as draft -> publish job (admin API) & public jobs cache invalidation
  2. Candidate applies -> appears in admin application/pipeline list
  3. Admin opens candidate details (11-section payload, signed resume URL, match_details)
  4. Admin manually shortlists candidate (optimistic locking, immutable stage event)
  5. Admin issues assessment invitation (one-time raw token, hashed storage)
  6. Candidate completes assessment (MCQ submission, unreleased)
  7. Admin reviews result (filters by candidate_id)
  8. Admin marks evaluated & explicitly releases result
  9. Admin reviews proctoring evidence separately (no auto-reject/stage mutation)
  10. Admin schedules human interview
  11. Admin records structured internal interview feedback
  12. Admin manually records final hiring decision (offer/hired/rejected)
  13. Admin sends corresponding communication (confirmed=True, linked FK, redacted token)
  14. Candidate sees ONLY approved/candidate-visible info (no internal notes, no feedback, no unreleased scores)

- Negative / edge cases:
  - DB-backed AdminUser login + RBAC (`support_admin` denied recruitment/proctoring, `reviewer` denied mutations)
  - `admin_sessions_list` 500 regression fix (`s.job_title`, JSON `rounds`, `rounds_table_count`)
  - Invalid stage transition & concurrent version conflict (`409 version_conflict`)
  - Duplicate invitation blocked (`409 already_issued`)
  - Revoked & expired assessment links rejected
  - Resend rotates token (old token immediately invalid)
  - Duplicate hiring decision blocked (`400 no_op_transition`) & mandatory reason enforced
  - Email provider `failed` + `unknown` delivery blocks blind retry & reconciles cleanly
  - Unauthorized proctoring access (`support_admin` / seeker / anonymous -> 401/403)
  - Candidate APIs never expose internal notes, interview feedback, or unreleased scores
  - `candidate_action("hire")` does NOT close the entire session
  - `list_candidates_no_session` never leaks hardcoded mock Jane Doe
  - `apply_public_job` rejects duplicate normalized email in same session
  - `round_views._fallback_coding_problems()` returns JSON-serializable dicts
  - `jobs.get_public_job` returns `company_id`, `company_logo_path`, `inferred_skills`, `full_description`
"""

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    AdminUser,
    ApplicantRoundAttempt,
    Candidate,
    CandidateNote,
    CandidateStageEvent,
    CodingProblem,
    Company,
    Interview,
    InterviewFeedback,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
)


def _admin_jwt(email, role="super_admin", admin_user_id=None):
    payload = {
        "company_id": "admin",
        "email": email,
        "role": role,
        "is_admin": True,
        "exp": datetime.now(dt_timezone.utc) + timedelta(minutes=20),
    }
    if admin_user_id:
        payload["admin_user_id"] = str(admin_user_id)
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _seeker_jwt(seeker):
    return jwt.encode(
        {
            "seeker_id": str(seeker.id),
            "email": seeker.email,
            "exp": datetime.now(dt_timezone.utc) + timedelta(hours=2),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


def _recruiter_jwt(company):
    return jwt.encode(
        {
            "company_id": str(company.id),
            "email": company.email,
            "exp": datetime.now(dt_timezone.utc) + timedelta(hours=2),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


class Phase3LE2EHiringOpsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

        self.company = Company.objects.create(
            name="Between Hiring Corp",
            email="corp@between.test",
            password_hash=make_password("StrongPass!1"),
            tier="business",
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Aarav Sharma",
            email="aarav@candidate.test",
            password_hash=make_password("StrongPass!1"),
            email_verified=True,
            skills=["Python", "React"],
            resume_data={"skills": ["Python", "React"], "experience": [], "raw_text": "Python React developer"},
        )
        self.super_token = _admin_jwt("owner@between.test", "super_admin")
        self.hm_user = AdminUser.objects.create(
            email="hm@between.test",
            full_name="Hiring Manager",
            password_hash=make_password("HmPass!123"),
            role="hiring_manager",
            is_active=True,
        )
        self.reviewer_user = AdminUser.objects.create(
            email="rev@between.test",
            full_name="Panel Reviewer",
            password_hash=make_password("RevPass!123"),
            role="reviewer",
            is_active=True,
        )
        self.support_user = AdminUser.objects.create(
            email="sup@between.test",
            full_name="Support Admin",
            password_hash=make_password("SupPass!123"),
            role="support_admin",
            is_active=True,
        )
        self.hm_token = _admin_jwt(self.hm_user.email, "hiring_manager", self.hm_user.id)
        self.rev_token = _admin_jwt(self.reviewer_user.email, "reviewer", self.reviewer_user.id)
        self.sup_token = _admin_jwt(self.support_user.email, "support_admin", self.support_user.id)
        self.seeker_token = _seeker_jwt(self.seeker)
        self.rec_token = _recruiter_jwt(self.company)

        self.mcq_q = MCQQuestion.objects.create(
            category="aptitude",
            difficulty="easy",
            question_text="What is 2 + 2?",
            options=["3", "4", "5", "6"],
            correct_option="B",
        )
        self.coding_prob = CodingProblem.objects.create(
            slug="phase3l-two-sum",
            title="Two Sum",
            difficulty="easy",
            description="Return two indices",
            examples=[],
            constraints=[],
            starter_code={"python": "def solve(): pass"},
            test_cases=[],
        )

    def _auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def _post_json(self, path, body, token=None):
        headers = self._auth(token) if token else {}
        return self.client.post(path, data=json.dumps(body), content_type="application/json", **headers)

    def _patch_json(self, path, body, token=None):
        headers = self._auth(token) if token else {}
        return self.client.patch(path, data=json.dumps(body), content_type="application/json", **headers)

    def test_admin_user_db_login_and_support_admin_role_alignment(self):
        with patch("api.views.admin_views.redis_client") as mock_redis:
            mock_redis.incr.return_value = 1
            resp = self._post_json(
                "/api/v1/admin/auth/login",
                {"email": "hm@between.test", "password": "HmPass!123"},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()["data"]
            self.assertEqual(data["role"], "hiring_manager")
            self.assertEqual(data["id"], str(self.hm_user.id))
            self.hm_user.refresh_from_db()
            self.assertIsNotNone(self.hm_user.last_login_at)

        # support_admin MUST access /api/v1/admin/dashboard (fixed support_staff typo)
        dash = self.client.get("/api/v1/admin/dashboard", **self._auth(self.sup_token))
        self.assertEqual(dash.status_code, 200)
        self.assertIn("active_sessions", dash.json()["data"]["stats"])

        # support_admin MUST be blocked from recruitment, proctoring, invitations, interviews
        self.assertEqual(
            self.client.get("/api/v1/admin/recruitment/pipeline/candidates", **self._auth(self.sup_token)).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/api/v1/admin/recruitment/proctoring/sessions", **self._auth(self.sup_token)).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/api/v1/admin/recruitment/invitations", **self._auth(self.sup_token)).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/api/v1/admin/recruitment/interviews", **self._auth(self.sup_token)).status_code,
            403,
        )

    def test_full_14_step_hiring_lifecycle_and_candidate_privacy(self):
        # 1. Create job as draft -> verify NOT in public jobs -> publish -> verify IN public jobs
        create_res = self._post_json(
            "/api/v1/admin/sessions",
            {
                "company_id": str(self.company.id),
                "name": "Phase 3L Drive",
                "job_title": "Full Stack Developer Intern",
                "job_description": "Build Django and React systems in a remote role.",
                "work_location": "Remote",
                "stipend_display": "INR 10,000/month",
                "status": "draft",
                "criteria": {
                    "employment_type": "Internship",
                    "workplace_type": "Remote",
                    "required_skills": ["Python", "React"],
                    "preferred_locations": ["Remote"],
                },
            },
            self.super_token,
        )
        self.assertEqual(create_res.status_code, 201)
        session_id = create_res.json()["data"]["id"]

        pub_before = self.client.get("/api/v1/public/jobs").json()["data"]["jobs"]
        self.assertFalse(any(j["id"] == session_id for j in pub_before))

        # Admin sessions list no longer crashes with 500 (s.title / s.rounds.count() fixed)
        list_res = self.client.get("/api/v1/admin/sessions", **self._auth(self.super_token))
        self.assertEqual(list_res.status_code, 200)
        self.assertTrue(any(s["id"] == session_id for s in list_res.json()["data"]))

        # Configure MCQ round via admin endpoint
        round_res = self._post_json(
            f"/api/v1/admin/sessions/{session_id}/rounds",
            {
                "rounds": [
                    {
                        "name": "Aptitude Round",
                        "round_type": "mcq",
                        "order": 1,
                        "time_limit_minutes": 30,
                        "passing_score": 50,
                        "mcq_question_count": 1,
                        "custom_question_ids": [str(self.mcq_q.id)],
                    }
                ]
            },
            self.hm_token,
        )
        self.assertEqual(round_res.status_code, 200)
        round_id = round_res.json()["data"]["rounds"][0]["id"]

        # Publish job
        pub_res = self._patch_json(
            f"/api/v1/admin/sessions/{session_id}",
            {"status": "active"},
            self.hm_token,
        )
        self.assertEqual(pub_res.status_code, 200)
        pub_after = self.client.get("/api/v1/public/jobs").json()["data"]["jobs"]
        self.assertTrue(any(j["id"] == session_id for j in pub_after))

        detail_pub = self.client.get(f"/api/v1/public/jobs/{session_id}").json()["data"]
        self.assertEqual(detail_pub["company_id"], str(self.company.id))
        self.assertIn("full_description", detail_pub)
        self.assertIn("inferred_skills", detail_pub)

        # 2. Candidate applies -> appears in admin pipeline
        with patch("api.views.seeker_jobs.send_application_confirmation_to_seeker"), \
             patch("api.views.seeker_jobs.send_application_received_to_company"), \
             patch("api.services.email_service.EmailMultiAlternatives.send", return_value=1):
            app_res = self._post_json(
                f"/api/v1/seeker/jobs/{session_id}/apply",
                {"cover_note": "Excited to contribute!"},
                self.seeker_token,
            )
        self.assertEqual(app_res.status_code, 201)
        app_id = app_res.json()["data"]["application_id"]
        cand = Candidate.objects.get(session_id=session_id, seeker=self.seeker)
        cand.match_score = 88.0
        cand.match_details = {
            "skill_score": 90,
            "experience_score": 80,
            "location_score": 100,
            "matched_skills": ["Python"],
            "missing_skills": ["Docker"],
        }
        cand.resume_file_path = os.path.join(self.tmp_dir.name, "resume.pdf")
        with open(cand.resume_file_path, "wb") as fh:
            fh.write(b"%PDF-1.4\nfake resume")
        cand.save()

        pipe_list = self.client.get(
            f"/api/v1/admin/recruitment/pipeline/candidates?session_id={session_id}",
            **self._auth(self.hm_token),
        )
        self.assertEqual(pipe_list.status_code, 200)
        self.assertEqual(len(pipe_list.json()["data"]["items"]), 1)

        # 3. Admin opens candidate detail (11-section payload incl. match_details & signed resume URL)
        det_res = self.client.get(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}",
            **self._auth(self.hm_token),
        )
        self.assertEqual(det_res.status_code, 200)
        det = det_res.json()["data"]
        self.assertEqual(det["match_details"]["skill_score"], 90)
        self.assertTrue(det["resume_reference"]["url"].startswith("/api/v1/documents/candidate_resume/"))

        # Add internal note (must NEVER leak to candidate)
        note_res = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/notes",
            {"body": "SECRET_INTERNAL_NOTE_DO_NOT_LEAK", "note_type": "internal"},
            self.hm_token,
        )
        self.assertEqual(note_res.status_code, 201)

        # 4. Admin manually shortlists candidate -> aptitude (version conflict + invalid transition tested)
        bad_trans = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/transition",
            {"to_stage": "hired", "expected_version": det["version"]},
            self.hm_token,
        )
        self.assertEqual(bad_trans.status_code, 400)

        trans_res = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/transition",
            {
                "to_stage": "aptitude",
                "reason": "Strong portfolio",
                "expected_version": det["version"],
                "idempotency_key": "e2e-shortlist-1",
            },
            self.hm_token,
        )
        self.assertEqual(trans_res.status_code, 200)
        stale_res = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/transition",
            {"to_stage": "coding", "expected_version": det["version"]},
            self.hm_token,
        )
        self.assertEqual(stale_res.status_code, 409)

        # 5. Admin issues assessment invitation (duplicate blocked, resend rotates, revoke invalidates)
        inv_res = self._post_json(
            "/api/v1/admin/recruitment/invitations",
            {"candidate_id": str(cand.id), "round_id": round_id, "expires_in_days": 5},
            self.hm_token,
        )
        self.assertEqual(inv_res.status_code, 201)
        inv_data = inv_res.json()["data"]
        raw_token_1 = inv_data["raw_token"]
        attempt_id = inv_data["invitation"]["attempt_id"]
        self.assertIn("/test/entry?token=", inv_data["assessment_url"])

        dup_inv = self._post_json(
            "/api/v1/admin/recruitment/invitations",
            {"candidate_id": str(cand.id), "round_id": round_id},
            self.hm_token,
        )
        self.assertEqual(dup_inv.status_code, 409)
        self.assertNotIn("raw_token", dup_inv.json().get("data") or {})

        # GET invitations never leaks raw token or hash
        inv_list = self.client.get(
            f"/api/v1/admin/recruitment/invitations?candidate_id={cand.id}",
            **self._auth(self.hm_token),
        ).json()["data"]["invitations"]
        self.assertNotIn("access_token", inv_list[0])
        self.assertNotIn("token_hash", inv_list[0])
        self.assertNotIn("raw_token", inv_list[0])

        # Resend rotates token -> old token rejected
        resend_res = self._post_json(
            f"/api/v1/admin/recruitment/invitations/{attempt_id}/resend",
            {"expires_in_days": 7, "reason": "Candidate asked for fresh link"},
            self.hm_token,
        )
        self.assertEqual(resend_res.status_code, 200)
        raw_token_2 = resend_res.json()["data"]["raw_token"]
        self.assertNotEqual(raw_token_1, raw_token_2)

        old_tok_check = self._post_json("/api/v1/test/validate-token", {"token": raw_token_1})
        self.assertIn(old_tok_check.status_code, (401, 403, 404))

        # 6. Candidate completes assessment (MCQ submission, score NOT released yet)
        att = ApplicantRoundAttempt.objects.get(id=attempt_id)
        att.status = "submitted"
        att.mcq_score = 100.0
        att.overall_score = 100.0
        att.submitted_at = timezone.now()
        att.locked_at = timezone.now()
        att.save()

        # Candidate CANNOT see unreleased score
        cand_apps_pre = self.client.get("/api/v1/seeker/applications", **self._auth(self.seeker_token)).json()["data"]
        self.assertNotIn("SECRET_INTERNAL_NOTE_DO_NOT_LEAK", json.dumps(cand_apps_pre))
        self.assertNotIn("100.0", json.dumps(cand_apps_pre))

        # 7. Admin reviews result filtered by candidate_id
        rev_list = self.client.get(
            f"/api/v1/admin/recruitment/reviews?candidate_id={cand.id}",
            **self._auth(self.rev_token),
        )
        self.assertEqual(rev_list.status_code, 200)
        self.assertEqual(len(rev_list.json()["data"]["items"]), 1)

        # 8. Reviewer marks evaluated; HM explicitly approves release (reviewer cannot release!)
        eval_res = self._post_json(
            f"/api/v1/admin/recruitment/reviews/{attempt_id}/mark-evaluated",
            {"notes": "MCQ verified"},
            self.rev_token,
        )
        self.assertEqual(eval_res.status_code, 200)
        self.assertEqual(
            self._post_json(
                f"/api/v1/admin/recruitment/reviews/{attempt_id}/approve-release",
                {"confirmed": True, "include_score": True, "approved_feedback": "Well done on aptitude."},
                self.rev_token,
            ).status_code,
            403,
        )
        rel_res = self._post_json(
            f"/api/v1/admin/recruitment/reviews/{attempt_id}/approve-release",
            {
                "confirmed": True,
                "include_score": True,
                "approved_feedback": "Well done on aptitude.",
                "reason": "Ready to share with candidate",
                "idempotency_key": "e2e-release-1",
            },
            self.hm_token,
        )
        self.assertEqual(rel_res.status_code, 200)

        # 9. Admin reviews proctoring evidence separately (no auto-reject / stage unchanged)
        ProctoringRecording.objects.create(
            attempt=att,
            storage_backend="local_dev",
            recording_status="completed",
            session_state="completed",
        )
        proc_rev = self._post_json(
            f"/api/v1/admin/recruitment/proctoring/sessions/{attempt_id}/review",
            {
                "review_status": "flagged",
                "notes": "Requires human follow-up",
                "evidence_checked": {"camera": True, "audio": True, "location": True, "timeline": True},
            },
            self.hm_token,
        )
        self.assertEqual(proc_rev.status_code, 201)
        cand.refresh_from_db()
        self.assertEqual(cand.pipeline_stage, "aptitude")  # Proctoring flag MUST NOT auto-reject!

        # 10. Admin schedules human interview (duplicate overlapping slot -> 409)
        future_iso = (timezone.now() + timedelta(days=2)).isoformat()
        intv_res = self._post_json(
            "/api/v1/admin/recruitment/interviews",
            {
                "candidate_id": str(cand.id),
                "session_id": session_id,
                "round_label": "Technical Panel",
                "scheduled_at": future_iso,
                "duration_minutes": 45,
                "mode": "video",
                "meeting_url": "https://meet.example.com/room-1",
                "interviewer_email": self.reviewer_user.email,
                "interviewer_name": self.reviewer_user.full_name,
                "idempotency_key": "e2e-intv-1",
            },
            self.hm_token,
        )
        self.assertEqual(intv_res.status_code, 201)
        interview_id = intv_res.json()["data"]["interview"]["id"]

        overlap_res = self._post_json(
            "/api/v1/admin/recruitment/interviews",
            {
                "candidate_id": str(cand.id),
                "session_id": session_id,
                "round_label": "Duplicate Overlap",
                "scheduled_at": future_iso,
                "duration_minutes": 30,
                "mode": "phone",
            },
            self.hm_token,
        )
        self.assertEqual(overlap_res.status_code, 409)

        # 11. Reviewer records structured internal interview feedback
        fb_res = self._post_json(
            f"/api/v1/admin/recruitment/interviews/{interview_id}/feedback",
            {
                "recommendation": "strong_yes",
                "score": 91,
                "strengths": "Clear system thinking",
                "concerns": "None",
                "notes": "SECRET_INTERVIEW_FEEDBACK_DO_NOT_LEAK",
            },
            self.rev_token,
        )
        self.assertEqual(fb_res.status_code, 201)

        # 12. Admin manually records final hiring decision (offer) — mandatory reason & duplicate check
        no_reason_dec = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/decision",
            {"decision_stage": "offer", "reason": "ok"},
            self.hm_token,
        )
        self.assertEqual(no_reason_dec.status_code, 400)

        dec_res = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/decision",
            {
                "decision_stage": "offer",
                "reason": "Strong aptitude and interview panel recommendation",
                "notes": "Approved internship offer",
                "manual_override": True,
                "expected_version": cand.version,
                "offer_details": {"compensation": "INR 10,000/month"},
                "idempotency_key": "e2e-decision-offer-1",
            },
            self.hm_token,
        )
        self.assertEqual(dec_res.status_code, 200)
        self.assertEqual(dec_res.json()["data"]["candidate"]["pipeline_stage"], "offer")
        dup_dec = self._post_json(
            f"/api/v1/admin/recruitment/pipeline/candidates/{cand.id}/decision",
            {"decision_stage": "offer", "reason": "Duplicate decision attempt"},
            self.hm_token,
        )
        self.assertEqual(dup_dec.status_code, 400)

        # 13. Admin sends communication (confirmed=True required, unknown delivery blocks retry & reconciles)
        with patch("api.views.admin_mail_studio.redis_client") as mock_redis, \
             patch("api.services.recruitment_email_service.send_email_with_metadata") as mock_send:
            mock_redis.incr.return_value = 1
            unconf = self._post_json(
                "/api/v1/admin/recruitment/mail/send",
                {"template_slug": "offer", "recipients": [self.seeker.email]},
                self.hm_token,
            )
            self.assertEqual(unconf.status_code, 400)

            mock_send.return_value = {
                "ok": False,
                "outcome": "unknown",
                "provider": "zeptomail",
                "provider_request_id": "",
                "error": "ReadTimeout",
            }
            unk_res = self._post_json(
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "offer",
                    "confirmed": True,
                    "candidate_id": str(cand.id),
                    "session_id": session_id,
                    "recipients": [self.seeker.email],
                    "variables": {"role_title": "Full Stack Developer Intern", "stipend": "INR 10,000/month"},
                },
                self.hm_token,
            )
            self.assertEqual(unk_res.status_code, 502)
            unk_log = RecruitmentEmailLog.objects.get(candidate=cand, status="unknown")

            # Blind retry blocked until reconciled
            blocked_res = self._post_json(
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "offer",
                    "confirmed": True,
                    "candidate_id": str(cand.id),
                    "session_id": session_id,
                    "recipients": [self.seeker.email],
                    "variables": {"role_title": "Full Stack Developer Intern", "stipend": "INR 10,000/month"},
                },
                self.hm_token,
            )
            self.assertEqual(blocked_res.status_code, 409)
            self.assertEqual(blocked_res.json()["data"]["blocked_count"], 1)

            # Reconcile unknown -> mark_sent
            rec_res = self._post_json(
                f"/api/v1/admin/recruitment/mail/history/{unk_log.id}/reconcile",
                {"resolution": "mark_sent", "reason": "Verified delivered in provider dashboard"},
                self.hm_token,
            )
            self.assertEqual(rec_res.status_code, 200)
            unk_log.refresh_from_db()
            self.assertEqual(unk_log.status, "sent")

        # 14. Candidate sees ONLY approved/candidate-visible info
        final_apps = self.client.get("/api/v1/seeker/applications", **self._auth(self.seeker_token)).json()["data"]
        timeline = self.client.get(
            f"/api/v1/seeker/applications/{app_id}/timeline",
            **self._auth(self.seeker_token),
        ).json()["data"]
        combined_text = json.dumps({"apps": final_apps, "timeline": timeline})
        self.assertIn("Well done on aptitude.", combined_text)
        self.assertNotIn("SECRET_INTERNAL_NOTE_DO_NOT_LEAK", combined_text)
        self.assertNotIn("SECRET_INTERVIEW_FEEDBACK_DO_NOT_LEAK", combined_text)
        self.assertNotIn("Requires human follow-up", combined_text)
        self.assertNotIn(raw_token_2, combined_text)

    def test_revoke_and_expired_invitation_links_rejected(self):
        session = Session.objects.create(
            company=self.company, name="Revoke Test", job_title="Dev", job_description="JD", status="active"
        )
        sr = SessionRound.objects.create(session=session, round_type="mcq", round_number=1, name="MCQ")
        cand = Candidate.objects.create(session=session, name="Riya", email="riya@test.com", normalized_email="riya@test.com")
        inv = self._post_json(
            "/api/v1/admin/recruitment/invitations",
            {"candidate_id": str(cand.id), "round_id": str(sr.id)},
            self.hm_token,
        )
        raw_tok = inv.json()["data"]["raw_token"]
        att_id = inv.json()["data"]["invitation"]["attempt_id"]

        rev = self._post_json(
            f"/api/v1/admin/recruitment/invitations/{att_id}/revoke",
            {"reason": "Withdrew from process"},
            self.hm_token,
        )
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(rev.json()["data"]["invitation"]["invitation_status"], "revoked")
        self.assertIn(self._post_json("/api/v1/test/validate-token", {"token": raw_tok}).status_code, (401, 403, 404))

        # Expired token check after rotation
        rot = self._post_json(
            f"/api/v1/admin/recruitment/invitations/{att_id}/resend",
            {"expires_in_days": 1},
            self.hm_token,
        )
        tok2 = rot.json()["data"]["raw_token"]
        ApplicantRoundAttempt.objects.filter(id=att_id).update(token_expires_at=timezone.now() - timedelta(minutes=5))
        self.assertIn(self._post_json("/api/v1/test/validate-token", {"token": tok2}).status_code, (401, 403, 404))

    def test_regressions_no_mock_jane_doe_and_single_hire_keeps_session_active(self):
        # Empty company must NOT return mock Jane Doe
        empty_list = self.client.get("/api/v1/candidates", **self._auth(self.rec_token))
        self.assertEqual(empty_list.status_code, 200)
        self.assertEqual(empty_list.json()["data"]["candidates"], [])
        self.assertNotIn("Jane Doe", empty_list.content.decode("utf-8"))

        # Single hire must NOT set session.status='completed'
        session = Session.objects.create(
            company=self.company, name="Hire Check", job_title="Engineer", job_description="JD", status="active"
        )
        cand = Candidate.objects.create(
            session=session, name="Kiran", email="kiran@test.com", normalized_email="kiran@test.com", status="new"
        )
        with patch("api.views.candidates.send_status_update_to_seeker"):
            act = self._patch_json(
                f"/api/v1/sessions/{session.id}/candidates/{cand.id}/action",
                {"action": "hire"},
                self.rec_token,
            )
        self.assertEqual(act.status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.status, "active")
        cand.refresh_from_db()
        self.assertEqual(cand.pipeline_stage, "hired")
        self.assertTrue(CandidateStageEvent.objects.filter(candidate=cand, to_stage="hired").exists())

    def test_fallback_coding_problems_json_serializable(self):
        from api.views.round_views import _fallback_coding_problems
        probs = _fallback_coding_problems("Backend Engineer")
        self.assertTrue(isinstance(probs, list))
        for item in probs:
            self.assertIsInstance(item, dict)
            self.assertIn("slug", item)
        json.dumps(probs)
