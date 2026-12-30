"""
Phase 3C.1 — Candidate API Security & 14-State Status Mapping Tests
───────────────────────────────────────────────────────────────────
Covers:
1. GET my_applications and GET get_notifications execute zero DB writes
   (Notification, JobApplication, Candidate, ApplicantRoundAttempt) and zero
   outbound emails even when candidate.status="forwarded"/"hired"/"rejected"
   or result_announcement_date is past or missing (G1).
2. apply_job atomically creates Candidate with seeker, normalized_email,
   normalized_phone, applied_at, pipeline_stage="applied", initial immutable
   CandidateStageEvent, and ONLY a neutral "Application Submitted" seeker
   notification — zero "Shortlisted"/"Archived" notifications (G2, G4).
3. accept_offer leaves session.status == "active", enforces ownership (404),
   validates UUID (400), allows offer stage, and is idempotent (200) (G3).
4. application_detail enforces strict ownership (404 cross-seeker, 400 bad UUID,
   405 non-GET) and omits min_match_score, is_below_min_score, match_score,
   raw tokens, token_hash, GPS coords, CandidateNote, passing_score values, and
   unreleased scores/AI summaries/recommendations/transcripts (G7).
5. derive_candidate_status covers all 14 states and priority rules accurately.
6. Error sanitization (G12) prevents raw exception strings from leaking and
   validates UUIDs on mark_notification_read.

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

from api.models import (
    ApplicantRoundAttempt,
    Candidate,
    CandidateNote,
    CandidateStageEvent,
    Company,
    JobApplication,
    JobSeekerAccount,
    Notification,
    ProctoringConsent,
    ProctoringRecording,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import issue_round_invitation, revoke_invitation
from api.services.assessment_result_release_service import approve_result_release
from api.services.candidate_experience_service import derive_candidate_status
from api.views.seeker_auth import _make_seeker_token

# Stub only agents.interview_agent inside try/finally.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3CCandidateExperienceTests(unittest.TestCase):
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
        self.past_iso = (timezone.now() - timedelta(days=2)).isoformat()
        self.session = Session.objects.create(
            company=self.company,
            name="Intern Drive 3C",
            job_title="Backend Engineer Intern",
            job_description="Build secure APIs",
            status="active",
            criteria={"min_match_score": 85},
            inferred_skills=["Python", "Django"],
            rounds=[
                {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": self.past_iso},
                {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": self.past_iso},
                {"order": 3, "name": "AI Interview", "round_type": "interview", "result_announcement_date": None},
            ],
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=60
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding", passing_score=60
        )
        self.round_ai = SessionRound.objects.create(
            session=self.session, round_type="interview", round_number=3, name="AI Interview", passing_score=65
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Ananya Rao",
            email="Ananya.Rao@Example.com",
            password_hash="hash",
            phone="+91 (987) 654-3210",
            location="Bengaluru",
            resume_data={"total_experience_years": 2, "phone": "+91 9876543210"},
            skills=["Python", "Django", "SQL"],
        )
        self.other_seeker = JobSeekerAccount.objects.create(
            full_name="Vikram Sen",
            email="vikram@example.com",
            password_hash="hash",
            resume_data={"total_experience_years": 1},
            skills=["React"],
        )
        self.tok = _make_seeker_token(self.seeker)
        self.other_tok = _make_seeker_token(self.other_seeker)

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        from django.db import connections

        conn = connections["default"]
        if conn.vendor == "sqlite":
            with conn.cursor() as cur:
                cur.execute(f"DELETE FROM {CandidateStageEvent._meta.db_table}")
        Notification.objects.all().delete()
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

    def _create_app(self, seeker=None, stage="applied", legacy_status="new", app_status="applied", **cand_kwargs):
        s = seeker or self.seeker
        now = timezone.now()
        cand = Candidate.objects.create(
            session=self.session,
            seeker=s,
            name=s.full_name,
            email=s.email,
            normalized_email=s.email.strip().lower(),
            pipeline_stage=stage,
            status=legacy_status,
            current_round_index=cand_kwargs.pop("current_round_index", 1),
            applied_at=cand_kwargs.pop("applied_at", now),
            **cand_kwargs,
        )
        app = JobApplication.objects.create(
            seeker=s,
            session=self.session,
            candidate=cand,
            status=app_status,
            applied_at=cand.applied_at,
        )
        # Keep updated_at aligned with applied_at on creation when testing initial state.
        Candidate.objects.filter(id=cand.id).update(updated_at=cand.applied_at)
        JobApplication.objects.filter(id=app.id).update(updated_at=cand.applied_at)
        cand.refresh_from_db()
        app.refresh_from_db()
        return cand, app

    # ── G1: Zero writes and zero emails on GET endpoints ──────────────────────

    def test_get_endpoints_perform_zero_writes_and_zero_emails(self):
        cand, app = self._create_app(stage="applied", legacy_status="forwarded", app_status="applied", current_round_index=2)
        orig_updated_at = app.updated_at

        self.assertEqual(seeker_jobs.release_due_results_for_seeker(self.seeker), 0)

        with patch("api.services.email_service.send_status_update_to_seeker") as mock_status_email, patch(
            "api.services.email_service.send_email"
        ) as mock_send_email:
            r_apps = seeker_jobs.my_applications(
                self.factory.get("/api/v1/seeker/applications", HTTP_AUTHORIZATION=f"Bearer {self.tok}")
            )
            r_notifs = seeker_jobs.get_notifications(
                self.factory.get("/api/v1/seeker/notifications", HTTP_AUTHORIZATION=f"Bearer {self.tok}")
            )

        self.assertEqual(r_apps.status_code, 200)
        self.assertEqual(r_notifs.status_code, 200)
        mock_status_email.assert_not_called()
        mock_send_email.assert_not_called()

        app.refresh_from_db()
        self.assertEqual(app.status, "applied")
        self.assertEqual(app.updated_at, orig_updated_at)
        self.assertEqual(Notification.objects.filter(seeker=self.seeker).count(), 0)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=cand).count(), 0)

    # ── G2 & G4: apply_job linked Candidate, initial stage event, neutral notif ─

    def test_apply_job_high_and_low_match_create_linked_candidate_event_and_neutral_notification(self):
        # Test both high match (self.seeker) and low match (self.other_seeker).
        for seeker, tok in [(self.seeker, self.tok), (self.other_seeker, self.other_tok)]:
            with patch("api.views.seeker_jobs.send_application_received_to_company"), patch(
                "api.views.seeker_jobs.send_application_confirmation_to_seeker"
            ), patch("api.views.seeker_jobs.send_high_match_alert_to_recruiter"):
                resp = seeker_jobs.apply_job(
                    self.factory.post(
                        f"/api/v1/seeker/jobs/{self.session.id}/apply",
                        data=json.dumps({"cover_note": "Excited to contribute"}),
                        content_type="application/json",
                        HTTP_AUTHORIZATION=f"Bearer {tok}",
                    ),
                    str(self.session.id),
                )
            self.assertEqual(resp.status_code, 201)

            cand = Candidate.objects.get(session=self.session, seeker=seeker)
            self.assertEqual(cand.normalized_email, seeker.email.strip().lower())
            self.assertEqual(cand.pipeline_stage, "applied")
            self.assertIsNotNone(cand.applied_at)
            if seeker == self.seeker:
                self.assertEqual(cand.normalized_phone, "919876543210")

            events = list(CandidateStageEvent.objects.filter(candidate=cand))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].from_stage, "")
            self.assertEqual(events[0].to_stage, "applied")
            self.assertEqual(events[0].changed_by, "candidate")
            self.assertEqual(events[0].actor_type, "candidate")
            self.assertEqual(events[0].reason, "Candidate submitted application via job portal")

            seeker_notifs = list(Notification.objects.filter(seeker=seeker))
            self.assertEqual(len(seeker_notifs), 1)
            self.assertIn("Application Submitted", seeker_notifs[0].title)
            self.assertNotIn("Shortlisted", seeker_notifs[0].title)
            self.assertNotIn("Archived", seeker_notifs[0].title)
            self.assertNotIn("85%", seeker_notifs[0].message)
            self.assertNotIn("Match Score", seeker_notifs[0].message)

        # Company still received notifications for both applicants.
        self.assertEqual(Notification.objects.filter(company=self.company).count(), 2)

    # ── G3: accept_offer isolation, ownership, UUID validation, idempotency ───

    def test_accept_offer_preserves_active_session_checks_ownership_and_is_idempotent(self):
        cand, app = self._create_app(stage="offer", app_status="applied")
        _, other_app = self._create_app(seeker=self.other_seeker, stage="offer", app_status="applied")

        # Invalid UUID -> 400
        r_bad = seeker_jobs.accept_offer(
            self.factory.post("/api/v1/seeker/applications/not-a-uuid/accept", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            "not-a-uuid",
        )
        self.assertEqual(r_bad.status_code, 400)

        # Cross-seeker -> 404
        r_cross = seeker_jobs.accept_offer(
            self.factory.post(f"/api/v1/seeker/applications/{other_app.id}/accept", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(other_app.id),
        )
        self.assertEqual(r_cross.status_code, 404)

        # Ineligible stage -> 400
        cand_in, app_in = self._create_app(
            seeker=JobSeekerAccount.objects.create(full_name="New", email="new@example.com", password_hash="h"),
            stage="applied",
            app_status="applied",
        )
        r_inelig = seeker_jobs.accept_offer(
            self.factory.post(
                f"/api/v1/seeker/applications/{app_in.id}/accept",
                HTTP_AUTHORIZATION=f"Bearer {_make_seeker_token(app_in.seeker)}",
            ),
            str(app_in.id),
        )
        self.assertEqual(r_inelig.status_code, 400)

        # First acceptance succeeds & keeps session.status == "active"
        r_ok = seeker_jobs.accept_offer(
            self.factory.post(f"/api/v1/seeker/applications/{app.id}/accept", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        self.assertEqual(r_ok.status_code, 200)
        d1 = json.loads(r_ok.content)["data"]
        self.assertTrue(d1["accepted"])
        self.assertFalse(d1["already_accepted"])

        app.refresh_from_db()
        self.session.refresh_from_db()
        self.assertTrue(app.accepted_terms)
        self.assertEqual(self.session.status, "active")

        # Repeat acceptance is idempotent -> 200
        r_rep = seeker_jobs.accept_offer(
            self.factory.patch(f"/api/v1/seeker/applications/{app.id}/accept", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        self.assertEqual(r_rep.status_code, 200)
        d2 = json.loads(r_rep.content)["data"]
        self.assertTrue(d2["accepted"])
        self.assertTrue(d2["already_accepted"])
        self.assertEqual(cand.pipeline_stage, "offer")
        self.assertEqual(cand_in.pipeline_stage, "applied")

    # ── G7 & application_detail ownership/confidentiality ─────────────────────

    def test_application_detail_ownership_validation_and_strict_redaction(self):
        cand, app = self._create_app(stage="ai_interview", app_status="applied", match_score=42.5)
        _, other_app = self._create_app(seeker=self.other_seeker, stage="applied", app_status="applied")

        att_mcq, raw_mcq, _ = issue_round_invitation(cand, self.round_mcq)
        att_code, raw_code, _ = issue_round_invitation(cand, self.round_coding)
        att_ai, raw_ai, _ = issue_round_invitation(cand, self.round_ai)

        # Put sensitive data on attempts, recordings, and notes.
        att_mcq.status = "evaluated"
        att_mcq.mcq_score = 88.0
        att_mcq.save(update_fields=["status", "mcq_score"])
        att_code.status = "submitted"
        att_code.coding_score = None
        att_code.autosaved_payload = {"_coding_verification_status": "pending_verification"}
        att_code.save(update_fields=["status", "coding_score", "autosaved_payload"])
        att_ai.status = "submitted"
        att_ai.interview_score = 91.0
        att_ai.interview_summary = "SECRET_SUMMARY_3C"
        att_ai.interview_recommendation = "SECRET_STRONG_HIRE_3C"
        att_ai.interview_hiring_likelihood = "very_high"
        att_ai.interview_transcript = [{"q": "Q1", "a": "SECRET_TRANSCRIPT_3C"}]
        att_ai.save()

        ProctoringRecording.objects.create(
            attempt=att_ai,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=12.9716,
            initial_lng=77.5946,
            initial_accuracy_m=10.0,
        )
        CandidateNote.objects.create(
            candidate=cand,
            note_type="internal",
            body="INTERNAL_NOTE_NEVER_EXPOSE_3C",
            author_email="hm@between.indevs.in",
            author_role="hiring_manager",
        )

        # Method, UUID, and ownership checks
        self.assertEqual(
            seeker_jobs.application_detail(
                self.factory.post(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(app.id),
            ).status_code,
            405,
        )
        self.assertEqual(
            seeker_jobs.application_detail(
                self.factory.get("/api/v1/seeker/applications/bad-uuid", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                "bad-uuid",
            ).status_code,
            400,
        )
        self.assertEqual(
            seeker_jobs.application_detail(
                self.factory.get(f"/api/v1/seeker/applications/{other_app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(other_app.id),
            ).status_code,
            404,
        )
        self.assertEqual(
            seeker_jobs.application_detail(
                self.factory.get(f"/api/v1/seeker/applications/{uuid.uuid4()}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(uuid.uuid4()),
            ).status_code,
            404,
        )

        r_det = seeker_jobs.application_detail(
            self.factory.get(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        self.assertEqual(r_det.status_code, 200)
        raw_json = r_det.content.decode("utf-8")
        data = json.loads(raw_json)["data"]

        # Sensitive fields completely absent.
        for forbidden in (
            "min_match_score",
            "is_below_min_score",
            "match_score",
            "42.5",
            "88.0",
            "91.0",
            raw_mcq,
            raw_code,
            raw_ai,
            att_ai.token_hash,
            "12.9716",
            "77.5946",
            "SECRET_SUMMARY_3C",
            "SECRET_STRONG_HIRE_3C",
            "very_high",
            "SECRET_TRANSCRIPT_3C",
            "INTERNAL_NOTE_NEVER_EXPOSE_3C",
            "interview_summary",
            "interview_recommendation",
            "interview_hiring_likelihood",
            "interview_transcript",
        ):
            self.assertNotIn(forbidden, raw_json)

        self.assertEqual(data["candidate_status"], "interview_stage")
        self.assertEqual(data["candidate_status_label"], "Interview Stage")
        self.assertFalse(data["can_launch_round"])
        self.assertIsNone(data["test_link"])
        self.assertIsNone(data["rounds"][0]["passing_score"])
        self.assertIsNone(data["rounds"][1]["coding_verified"])
        self.assertEqual(data["rounds"][0]["round_id"], str(self.round_mcq.id))
        self.assertEqual(data["rounds"][0]["invitation_status"], "submitted")

        # After explicit recruiter release on coding round (still unverified), coding_verified is exposed as bool.
        att_code.status = "evaluated"
        att_code.coding_score = 75.0
        att_code.autosaved_payload = {}
        att_code.save(update_fields=["status", "coding_score", "autosaved_payload"])
        approve_result_release(
            str(att_code.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="Verified solution reviewed.",
            include_score=False,
        )
        r_after = seeker_jobs.application_detail(
            self.factory.get(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        after_data = json.loads(r_after.content)["data"]
        self.assertTrue(after_data["rounds"][1]["result_released"])
        self.assertTrue(after_data["rounds"][1]["coding_verified"])
        self.assertIsNone(after_data["rounds"][1]["score"])
        self.assertEqual(after_data["rounds"][1]["feedback"], "Verified solution reviewed.")
        self.assertIsNone(after_data["rounds"][0]["coding_verified"])

    def test_launchability_and_invitation_statuses_in_application_detail(self):
        cand, app = self._create_app(stage="aptitude", app_status="applied")
        att_mcq, _, _ = issue_round_invitation(cand, self.round_mcq)
        att_code, _, _ = issue_round_invitation(cand, self.round_coding)
        revoke_invitation(att_code, "replaced")

        r1 = seeker_jobs.application_detail(
            self.factory.get(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        d1 = json.loads(r1.content)["data"]
        self.assertEqual(d1["candidate_status"], "assessment_invited")
        self.assertTrue(d1["can_launch_round"])
        self.assertEqual(d1["launchable_round_id"], str(self.round_mcq.id))
        self.assertEqual(d1["launchable_round_name"], "Aptitude")
        self.assertEqual(d1["rounds"][0]["invitation_status"], "invited")
        self.assertEqual(d1["rounds"][1]["invitation_status"], "revoked")
        self.assertEqual(d1["rounds"][2]["invitation_status"], "not_invited")

        # Expired invitation is NOT launchable.
        att_mcq.token_expires_at = timezone.now() - timedelta(minutes=5)
        att_mcq.save(update_fields=["token_expires_at"])
        r2 = seeker_jobs.application_detail(
            self.factory.get(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        d2 = json.loads(r2.content)["data"]
        self.assertFalse(d2["can_launch_round"])
        self.assertIsNone(d2["launchable_round_id"])
        self.assertEqual(d2["rounds"][0]["invitation_status"], "expired")

    # ── All 14 candidate status states ────────────────────────────────────────

    def test_derive_candidate_status_covers_all_14_states(self):
        now = timezone.now()

        # 14. application_submitted
        cand, app = self._create_app(stage="applied", app_status="applied")
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "application_submitted")

        # 13. under_initial_review (assigned recruiter)
        cand.assigned_recruiter_email = "hm@between.indevs.in"
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "under_initial_review")

        # 13. under_initial_review (updated_at > applied_at + 1s)
        cand.assigned_recruiter_email = ""
        cand.updated_at = cand.applied_at + timedelta(seconds=5)
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "under_initial_review")

        # 12. assessment_submitted (fallback when submitted/completed and release_state != pending_evaluation)
        att_mcq, _, _ = issue_round_invitation(cand, self.round_mcq)
        att_mcq.status = "submitted"
        att_mcq.submitted_at = now
        att_mcq.save(update_fields=["status", "submitted_at"])
        with patch("api.services.candidate_experience_service.compute_release_state", return_value="other"):
            self.assertEqual(derive_candidate_status(app, cand, [att_mcq], now=now)["key"], "assessment_submitted")

        # 11. pending_evaluation (including unverified coding)
        att_code, _, _ = issue_round_invitation(cand, self.round_coding)
        att_code.status = "submitted"
        att_code.coding_score = None
        att_code.submitted_at = now + timedelta(seconds=1)
        att_code.autosaved_payload = {"_coding_verification_status": "pending_verification"}
        att_code.save()
        self.assertEqual(derive_candidate_status(app, cand, [att_mcq, att_code], now=now)["key"], "pending_evaluation")

        # 10. pending_recruiter_review (evaluated, not released)
        att_code.status = "evaluated"
        att_code.coding_score = 80.0
        att_code.autosaved_payload = {}
        att_code.save()
        self.assertEqual(derive_candidate_status(app, cand, [att_mcq, att_code], now=now)["key"], "pending_recruiter_review")

        # 9. result_released
        approve_result_release(
            str(att_code.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="Good job",
            include_score=False,
        )
        att_code.refresh_from_db()
        self.assertEqual(derive_candidate_status(app, cand, [att_mcq, att_code], now=now)["key"], "result_released")

        # 8. assessment_invited (supersedes interview_stage too)
        att_ai, _, _ = issue_round_invitation(cand, self.round_ai)
        cand.pipeline_stage = "ai_interview"
        self.assertEqual(derive_candidate_status(app, cand, [att_code, att_ai], now=now)["key"], "assessment_invited")

        # 7. assessment_in_progress (supersedes interview_stage and invited)
        att_ai.status = "in_progress"
        att_ai.started_at = now
        att_ai.save(update_fields=["status", "started_at"])
        self.assertEqual(derive_candidate_status(app, cand, [att_code, att_ai], now=now)["key"], "assessment_in_progress")

        # Also in_progress when started_at set with status="pending" and unlocked/unrevoked/unexpired.
        att_ai.status = "pending"
        att_ai.save(update_fields=["status"])
        self.assertEqual(derive_candidate_status(app, cand, [att_code, att_ai], now=now)["key"], "assessment_in_progress")

        # 6. interview_stage (no active invited/in_progress attempt)
        revoke_invitation(att_ai, "closed")
        self.assertEqual(derive_candidate_status(app, cand, [att_code, att_ai], now=now)["key"], "interview_stage")
        cand.pipeline_stage = "human_interview"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "interview_stage")

        # 5. final_decision
        cand.pipeline_stage = "final_selection"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "final_decision")

        # 4. on_hold
        cand.pipeline_stage = "on_hold"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "on_hold")

        # 3. rejected — hidden when unfinalized, shown when released or app.status == "rejected"
        cand.pipeline_stage = "rejected"
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "under_initial_review")
        self.assertEqual(derive_candidate_status(app, cand, [att_mcq], now=now)["key"], "pending_recruiter_review")
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "rejected")
        app.status = "rejected"
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "rejected")

        # 2. offer (via pipeline_stage="offer", pipeline_stage="hired", or app.status="hired")
        app.status = "applied"
        cand.pipeline_stage = "offer"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "offer")
        cand.pipeline_stage = "hired"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "offer")
        cand.pipeline_stage = "applied"
        app.status = "hired"
        self.assertEqual(derive_candidate_status(app, cand, [], now=now)["key"], "offer")

        # 1. withdrawn (highest priority)
        cand.pipeline_stage = "withdrawn"
        self.assertEqual(derive_candidate_status(app, cand, [att_code], now=now)["key"], "withdrawn")

    # ── G12: Exception sanitization & notification UUID validation ────────────

    def test_error_sanitization_and_notification_uuid_validation(self):
        # mark_notification_read validates UUID
        r_bad_notif = seeker_jobs.mark_notification_read(
            self.factory.patch("/api/v1/seeker/notifications/bad-id/read", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            "bad-id",
        )
        self.assertEqual(r_bad_notif.status_code, 400)

        secret_err = "DB_PASSWORD_LEAK_XYZ_999"
        _, app = self._create_app(stage="offer", app_status="applied")
        with patch.object(JobApplication.objects, "filter", side_effect=RuntimeError(secret_err)), patch.object(
            JobApplication.objects, "select_related", side_effect=RuntimeError(secret_err)
        ), patch.object(
            JobApplication.objects, "select_for_update", side_effect=RuntimeError(secret_err)
        ), self.assertLogs("api.views.seeker_jobs", level="ERROR"):
            for resp in (
                seeker_jobs.my_applications(
                    self.factory.get("/api/v1/seeker/applications", HTTP_AUTHORIZATION=f"Bearer {self.tok}")
                ),
                seeker_jobs.application_detail(
                    self.factory.get(f"/api/v1/seeker/applications/{app.id}", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                    str(app.id),
                ),
                seeker_jobs.accept_offer(
                    self.factory.post(f"/api/v1/seeker/applications/{app.id}/accept", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                    str(app.id),
                ),
            ):
                self.assertEqual(resp.status_code, 500)
                body = resp.content.decode("utf-8")
                self.assertNotIn(secret_err, body)
                self.assertIn("An internal error occurred.", body)

        with patch.object(Notification.objects, "filter", side_effect=RuntimeError(secret_err)), self.assertLogs(
            "api.views.seeker_jobs", level="ERROR"
        ):
            valid_nid = str(uuid.uuid4())
            for resp in (
                seeker_jobs.get_notifications(
                    self.factory.get("/api/v1/seeker/notifications", HTTP_AUTHORIZATION=f"Bearer {self.tok}")
                ),
                seeker_jobs.mark_notification_read(
                    self.factory.patch(f"/api/v1/seeker/notifications/{valid_nid}/read", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                    valid_nid,
                ),
                seeker_jobs.mark_all_notifications_read(
                    self.factory.post("/api/v1/seeker/notifications/read-all", HTTP_AUTHORIZATION=f"Bearer {self.tok}")
                ),
            ):
                self.assertEqual(resp.status_code, 500)
                body = resp.content.decode("utf-8")
                self.assertNotIn(secret_err, body)
                self.assertIn("An internal error occurred.", body)

        with patch("api.views.seeker_jobs.Session.objects.filter", side_effect=RuntimeError(secret_err)), self.assertLogs(
            "api.views.seeker_jobs", level="ERROR"
        ):
            r_apply = seeker_jobs.apply_job(
                self.factory.post(
                    f"/api/v1/seeker/jobs/{self.session.id}/apply",
                    data=json.dumps({}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {self.tok}",
                ),
                str(self.session.id),
            )
            self.assertEqual(r_apply.status_code, 500)
            self.assertNotIn(secret_err, r_apply.content.decode("utf-8"))
            self.assertIn("An internal error occurred.", r_apply.content.decode("utf-8"))
