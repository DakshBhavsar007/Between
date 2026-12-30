"""
Phase 3C.4 — Candidate Timeline & Neutral Event-Driven Notifications Tests
──────────────────────────────────────────────────────────────────────────
Covers:
1. build_candidate_timeline() & GET application_timeline strict allowlist:
   - Emits newest-first ISO-8601 candidate-visible events only:
     application_submitted, stage_updated (allowlisted; unfinalized rejected
     hidden, finalized rejected allowed), assessment_invited (label=
     "invitation_available"), assessment_started, assessment_submitted,
     result_released (neutral, zero score/feedback), email_sent (sent +
     non-test + allowlisted template_type or assessment_result_release slug).
   - Hard exclusion of CandidateNote, VerificationReview, AdminAuditLog,
     ProctoringConsent, ProctoringRecording, ProctoringEvent, GPS coords
     (23.023), raw tokens, token_hash, token_prefix, rendered_html, sent_by,
     error_summary, metadata, provider_request_id, changed_by, actor_type,
     reason, notes, idempotency_key, match_score, min_match_score,
     interview_summary, interview_recommendation, interview_transcript,
     unreleased scores, and released score/feedback text inside timeline JSON.
2. application_timeline endpoint security & read-only guarantees:
   - 405 on non-GET, 400 on invalid UUID, 404 on missing/cross-seeker app,
     500 sanitized error, zero DB writes on GET.
3. Neutral event-driven notifications:
   - Fresh submit_mcq, submit_coding, and finalize_interview each create
     exactly 1 neutral Notification (zero score, zero AI summary); idempotent
     replay creates zero duplicates.
   - Notification failure never breaks submission.
   - Candidates without linked JobApplication produce zero seeker notifications.
   - approve_result_release() creates exactly 1 neutral "Result Released"
     Notification containing zero score or feedback text; replay creates zero
     duplicates; notification failure preserves committed release state.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

from datetime import timedelta
import json
import sys
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.db import connections
from django.test import RequestFactory
from django.utils import timezone

from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    CandidateNote,
    CandidateStageEvent,
    Company,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    ProctoringConsent,
    ProctoringEvent,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.services.assessment_result_release_service import (
    approve_result_release,
    mark_attempt_evaluated,
)
from api.services.candidate_experience_service import build_candidate_timeline
from api.views.seeker_auth import _make_seeker_token

# Swap ONLY sys.modules["agents.interview_agent"] inside try/finally.
_mock_interview_mod = MagicMock()
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = _mock_interview_mod
try:
    from api.views import round_views, seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


_ALLOWED_TIMELINE_KEYS = frozenset({
    "id",
    "event_type",
    "title",
    "summary",
    "label",
    "timestamp",
})


class Phase3C4TimelineAndNotificationsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.base_time = timezone.now() - timedelta(days=5)
        self.company = Company.objects.create(
            name="Between AI",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3C.4 Drive",
            job_title="Full Stack Engineer",
            job_description="Build safe candidate workflows",
            status="active",
            criteria={"min_match_score": 85},
            inferred_skills=["Python", "React"],
            rounds=[
                {"order": 1, "name": "Aptitude Round", "round_type": "mcq"},
                {"order": 2, "name": "Coding Challenge", "round_type": "coding"},
                {"order": 3, "name": "AI Interview Round", "round_type": "interview"},
            ],
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude Round",
            passing_score=60,
            mcq_question_count=1,
            proctoring_policy={
                "require_camera": False,
                "require_microphone": False,
                "location_mode": "off",
                "require_fullscreen": False,
                "recording_enabled": False,
            },
            created_at=self.base_time,
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session,
            round_type="coding",
            round_number=2,
            name="Coding Challenge",
            passing_score=60,
            proctoring_policy={
                "require_camera": False,
                "require_microphone": False,
                "location_mode": "off",
                "require_fullscreen": False,
                "recording_enabled": False,
            },
            created_at=self.base_time + timedelta(hours=1),
        )
        self.round_ai = SessionRound.objects.create(
            session=self.session,
            round_type="interview",
            round_number=3,
            name="AI Interview Round",
            passing_score=65,
            proctoring_policy={
                "require_camera": False,
                "require_microphone": False,
                "location_mode": "off",
                "require_fullscreen": False,
                "recording_enabled": False,
            },
            created_at=self.base_time + timedelta(hours=2),
        )
        self.mcq_q = MCQQuestion.objects.create(
            category="logic",
            question_text="2 + 2 = ?",
            options={"A": "3", "B": "4", "C": "5", "D": "6"},
            correct_option="B",
            difficulty="easy",
            tags=[str(self.session.id)],
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Asha Patel",
            email="asha@example.com",
            password_hash="hash",
            resume_data={"total_experience_years": 2},
            skills=["Python", "React"],
        )
        self.other_seeker = JobSeekerAccount.objects.create(
            full_name="Rohan Mehta",
            email="rohan@example.com",
            password_hash="hash",
            resume_data={"total_experience_years": 3},
            skills=["Go"],
        )
        self.tok = _make_seeker_token(self.seeker)
        self.other_tok = _make_seeker_token(self.other_seeker)

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        conn = connections["default"]
        if conn.vendor == "sqlite":
            with conn.cursor() as cur:
                cur.execute(f"DELETE FROM {CandidateStageEvent._meta.db_table}")
        Notification.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        RecruitmentEmailLog.objects.all().delete()
        CandidateNote.objects.all().delete()
        ProctoringEvent.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        MCQQuestion.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        Company.objects.all().delete()

    def _create_app(self, seeker=None, stage="applied", app_status="applied", match_score=42.5):
        s = seeker or self.seeker
        cand = Candidate.objects.create(
            session=self.session,
            seeker=s,
            name=s.full_name,
            email=s.email,
            normalized_email=s.email.strip().lower(),
            pipeline_stage=stage,
            status="new",
            match_score=match_score,
            applied_at=self.base_time,
        )
        app = JobApplication.objects.create(
            seeker=s,
            session=self.session,
            candidate=cand,
            status=app_status,
            applied_at=self.base_time,
        )
        return cand, app

    # ── 1. Timeline allowlist, ordering & strict redaction ────────────────────

    def test_timeline_allowlist_ordering_and_strict_exclusion(self):
        cand, app = self._create_app(stage="aptitude", app_status="applied", match_score=42.5)

        # Stage events including secret fields and an unfinalized rejection.
        CandidateStageEvent.objects.create(
            candidate=cand,
            from_stage="",
            to_stage="applied",
            changed_by="SECRET_ACTOR_EMAIL",
            actor_type="admin",
            reason="SECRET_STAGE_REASON",
            notes="SECRET_STAGE_NOTES",
            idempotency_key="SECRET_IDEMPOTENCY_KEY_1",
            metadata={"internal": "SECRET_STAGE_METADATA"},
            created_at=self.base_time + timedelta(minutes=5),
        )
        CandidateStageEvent.objects.create(
            candidate=cand,
            from_stage="applied",
            to_stage="aptitude",
            changed_by="SECRET_HM_ACTOR",
            actor_type="admin",
            reason="SECRET_ADVANCE_REASON",
            notes="SECRET_ADVANCE_NOTES",
            metadata={"k": "SECRET_META_2"},
            created_at=self.base_time + timedelta(hours=1),
        )
        CandidateStageEvent.objects.create(
            candidate=cand,
            from_stage="aptitude",
            to_stage="rejected",
            changed_by="SECRET_REJ_ACTOR",
            reason="SECRET_UNFINALIZED_REJECTION",
            created_at=self.base_time + timedelta(hours=2),
        )
        CandidateStageEvent.objects.create(
            candidate=cand,
            from_stage="aptitude",
            to_stage="human_interview",
            changed_by="SECRET_INT_ACTOR",
            created_at=self.base_time + timedelta(hours=3),
        )

        # Attempts with sensitive scores, tokens, AI summaries, and released feedback.
        att_mcq, raw_mcq_tok, _ = issue_round_invitation(cand, self.round_mcq)
        att_mcq.started_at = self.base_time + timedelta(hours=4)
        att_mcq.submitted_at = self.base_time + timedelta(hours=4, minutes=30)
        att_mcq.status = "submitted"
        att_mcq.mcq_score = 88.5
        att_mcq.mcq_questions_served = [str(self.mcq_q.id)]
        att_mcq.save()

        mark_attempt_evaluated(
            str(att_mcq.id),
            actor_email="reviewer@between.indevs.in",
            actor_role="reviewer",
            note="SECRET_EVAL_NOTE",
        )
        approve_result_release(
            str(att_mcq.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="SECRET_APPROVED_FEEDBACK_PREVIEW",
            include_score=True,
            reason="SECRET_APPROVAL_REASON",
            idempotency_key="rel-mcq-1",
        )
        att_mcq.refresh_from_db()

        att_ai, raw_ai_tok, _ = issue_round_invitation(cand, self.round_ai)
        att_ai.started_at = self.base_time + timedelta(hours=5)
        att_ai.submitted_at = self.base_time + timedelta(hours=5, minutes=45)
        att_ai.status = "submitted"
        att_ai.interview_score = 91.2
        att_ai.interview_summary = "SECRET_INTERVIEW_SUMMARY"
        att_ai.interview_recommendation = "SECRET_STRONG_HIRE"
        att_ai.interview_hiring_likelihood = "very_high"
        att_ai.interview_transcript = [{"q": "Q1", "a": "SECRET_TRANSCRIPT"}]
        att_ai.save()

        # Forbidden records across internal/proctoring/audit models.
        CandidateNote.objects.create(
            candidate=cand,
            note_type="internal",
            body="SECRET_CANDIDATE_NOTE_BODY",
            author_email="hm@between.indevs.in",
            author_role="hiring_manager",
        )
        VerificationReview.objects.create(
            attempt=att_ai,
            reviewer_email="rev@between.indevs.in",
            reviewer_role="reviewer",
            verdict="flagged_for_review",
            ai_concern_note="SECRET_AI_CONCERN_NOTE",
            internal_notes="SECRET_VERIFICATION_INTERNAL_NOTE",
        )
        AdminAuditLog.objects.create(
            admin_email="admin@between.indevs.in",
            admin_role="super_admin",
            action="SECRET_AUDIT_ACTION",
            target_type="assessment_attempt",
            target_id=str(att_ai.id),
            details={"secret": "SECRET_AUDIT_DETAIL"},
        )
        ProctoringConsent.objects.create(
            candidate=cand,
            attempt=att_ai,
            location_mode="required_gps",
            consent_location=True,
            accommodation_note="SECRET_ACCOMMODATION_NOTE",
        )
        rec = ProctoringRecording.objects.create(
            attempt=att_ai,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=23.023,
            initial_lng=72.571,
            latest_lat=23.023,
            latest_lng=72.571,
        )
        ProctoringEvent.objects.create(
            attempt=att_ai,
            recording=rec,
            event_type="SECRET_PROCTORING_EVENT",
            details={"note": "SECRET_PROCTORING_DETAIL"},
        )

        # Outbound emails: 2 allowed (sent, non-test, allowlisted/release slug) + 3 excluded.
        RecruitmentEmailLog.objects.create(
            recipient_email=cand.email,
            candidate=cand,
            session=self.session,
            template_type="aptitude",
            template_slug="aptitude_invite",
            subject="SECRET_EMAIL_SUBJECT_1",
            rendered_html="<p>SECRET_RENDERED_HTML_BODY</p>",
            status="sent",
            provider="zeptomail",
            provider_request_id="SECRET_PROVIDER_REQ_ID",
            error_summary="SECRET_ERROR_SUMMARY",
            metadata={"extra": "SECRET_EMAIL_METADATA"},
            sent_by="SECRET_SENDER@between.indevs.in",
            is_test_send=False,
            created_at=self.base_time + timedelta(hours=3, minutes=30),
        )
        RecruitmentEmailLog.objects.create(
            recipient_email=cand.email,
            candidate=cand,
            session=self.session,
            template_type="custom",
            template_slug="assessment_result_release",
            subject="SECRET_RELEASE_SUBJECT",
            rendered_html="<p>SECRET_RELEASE_HTML</p>",
            status="sent",
            sent_by="SECRET_RELEASE_SENDER@between.indevs.in",
            is_test_send=False,
            created_at=self.base_time + timedelta(hours=6),
        )
        # Excluded: test send
        RecruitmentEmailLog.objects.create(
            recipient_email=cand.email,
            candidate=cand,
            session=self.session,
            template_type="offer",
            subject="Test Offer",
            status="sent",
            is_test_send=True,
            created_at=self.base_time + timedelta(hours=7),
        )
        # Excluded: failed send
        RecruitmentEmailLog.objects.create(
            recipient_email=cand.email,
            candidate=cand,
            session=self.session,
            template_type="shortlisting",
            subject="Failed Send",
            status="failed",
            is_test_send=False,
            created_at=self.base_time + timedelta(hours=8),
        )
        # Excluded: non-allowlisted custom email
        RecruitmentEmailLog.objects.create(
            recipient_email=cand.email,
            candidate=cand,
            session=self.session,
            template_type="custom",
            template_slug="internal_custom_blast",
            subject="Custom Secret",
            status="sent",
            is_test_send=False,
            created_at=self.base_time + timedelta(hours=9),
        )

        # Call endpoint with GET and ensure zero DB writes occur.
        with patch.object(Notification.objects, "create") as mock_notif_create:
            req = self.factory.get(
                f"/api/v1/seeker/applications/{app.id}/timeline",
                HTTP_AUTHORIZATION=f"Bearer {self.tok}",
            )
            resp = seeker_jobs.application_timeline(req, str(app.id))

        self.assertEqual(resp.status_code, 200)
        mock_notif_create.assert_not_called()

        raw_json = resp.content.decode("utf-8")
        body = json.loads(raw_json)
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["application_id"], str(app.id))
        items = body["data"]["items"]
        self.assertTrue(len(items) > 0)

        # Strictly allowlisted keys only on every item.
        for item in items:
            self.assertTrue(set(item.keys()).issubset(_ALLOWED_TIMELINE_KEYS), f"Unexpected keys: {item.keys()}")
            self.assertIsInstance(item["timestamp"], str)

        # Verify newest-first ordering.
        timestamps = [item["timestamp"] for item in items]
        self.assertEqual(timestamps, sorted(timestamps, reverse=True))

        # Expected event types present.
        event_types = {item["event_type"] for item in items}
        self.assertEqual(
            event_types,
            {
                "application_submitted",
                "stage_updated",
                "assessment_invited",
                "assessment_started",
                "assessment_submitted",
                "result_released",
                "email_sent",
            },
        )
        # Invited event carries label="invitation_available".
        invited_items = [i for i in items if i["event_type"] == "assessment_invited"]
        self.assertEqual(len(invited_items), 2)
        for inv in invited_items:
            self.assertEqual(inv["label"], "invitation_available")

        # Exactly 2 allowlisted sent emails (aptitude + assessment_result_release slug).
        email_items = [i for i in items if i["event_type"] == "email_sent"]
        self.assertEqual(len(email_items), 2)
        email_titles = {i["title"] for i in email_items}
        self.assertIn("Aptitude assessment update sent", email_titles)
        self.assertIn("Assessment result update email sent", email_titles)

        # Result released event is strictly neutral (zero score or feedback preview).
        released_items = [i for i in items if i["event_type"] == "result_released"]
        self.assertEqual(len(released_items), 1)
        self.assertEqual(released_items[0]["title"], "Result released for Aptitude Round")
        self.assertEqual(released_items[0]["summary"], "Approved feedback is available in your application.")

        # Unfinalized rejected stage event hidden.
        stage_titles = [i["title"] for i in items if i["event_type"] == "stage_updated"]
        self.assertIn("Application received", stage_titles)
        self.assertIn("Aptitude assessment stage", stage_titles)
        self.assertIn("Interview stage", stage_titles)
        self.assertNotIn("Application not selected", stage_titles)

        # Hard exclusion substrings completely absent from serialized timeline JSON.
        forbidden_tokens = [
            "changed_by",
            "actor_type",
            "reason",
            "notes",
            "idempotency_key",
            "CandidateNote",
            "SECRET_CANDIDATE_NOTE_BODY",
            "VerificationReview",
            "SECRET_AI_CONCERN_NOTE",
            "SECRET_VERIFICATION_INTERNAL_NOTE",
            "AdminAuditLog",
            "SECRET_AUDIT_ACTION",
            "SECRET_AUDIT_DETAIL",
            "SECRET_ACCOMMODATION_NOTE",
            "SECRET_PROCTORING_EVENT",
            "SECRET_PROCTORING_DETAIL",
            "23.023",
            "72.571",
            raw_mcq_tok,
            raw_ai_tok,
            att_mcq.token_hash,
            att_ai.token_hash,
            att_mcq.token_prefix,
            att_ai.token_prefix,
            "token_hash",
            "token_prefix",
            "access_token",
            "rendered_html",
            "SECRET_RENDERED_HTML_BODY",
            "SECRET_RELEASE_HTML",
            "SECRET_EMAIL_SUBJECT_1",
            "SECRET_RELEASE_SUBJECT",
            "sent_by",
            "SECRET_SENDER@between.indevs.in",
            "SECRET_RELEASE_SENDER@between.indevs.in",
            "error_summary",
            "SECRET_ERROR_SUMMARY",
            "provider_request_id",
            "SECRET_PROVIDER_REQ_ID",
            "SECRET_EMAIL_METADATA",
            "interview_summary",
            "SECRET_INTERVIEW_SUMMARY",
            "SECRET_STRONG_HIRE",
            "SECRET_TRANSCRIPT",
            "SECRET_APPROVED_FEEDBACK_PREVIEW",
            "SECRET_EVAL_NOTE",
            "SECRET_APPROVAL_REASON",
            "SECRET_ACTOR_EMAIL",
            "SECRET_STAGE_REASON",
            "SECRET_STAGE_NOTES",
            "SECRET_IDEMPOTENCY_KEY_1",
            "SECRET_STAGE_METADATA",
            "SECRET_HM_ACTOR",
            "SECRET_ADVANCE_REASON",
            "SECRET_ADVANCE_NOTES",
            "SECRET_META_2",
            "SECRET_REJ_ACTOR",
            "SECRET_UNFINALIZED_REJECTION",
            "SECRET_INT_ACTOR",
            "match_score",
            "min_match_score",
            "42.5",
            "88.5",
            "91.2",
        ]
        for secret in forbidden_tokens:
            if secret:
                self.assertNotIn(secret, raw_json, f"Forbidden token leaked in timeline: {secret}")

    def test_timeline_shows_rejected_stage_only_when_app_status_rejected(self):
        cand, app = self._create_app(stage="rejected", app_status="rejected")
        CandidateStageEvent.objects.create(
            candidate=cand,
            from_stage="aptitude",
            to_stage="rejected",
            changed_by="hm@between.indevs.in",
            reason="Do not expose this reason",
            created_at=self.base_time + timedelta(hours=1),
        )
        items = build_candidate_timeline(app, cand, [])
        stage_titles = [i["title"] for i in items if i["event_type"] == "stage_updated"]
        self.assertIn("Application not selected", stage_titles)
        self.assertNotIn("Do not expose this reason", json.dumps(items))

    # ── 2. Timeline endpoint access control & validation ──────────────────────

    def test_timeline_endpoint_auth_validation_and_zero_writes(self):
        cand, app = self._create_app(stage="applied", app_status="applied")
        _, other_app = self._create_app(seeker=self.other_seeker, stage="applied", app_status="applied")
        orig_app_updated = app.updated_at

        # Non-GET -> 405
        self.assertEqual(
            seeker_jobs.application_timeline(
                self.factory.post(f"/api/v1/seeker/applications/{app.id}/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(app.id),
            ).status_code,
            405,
        )
        # Invalid UUID -> 400
        self.assertEqual(
            seeker_jobs.application_timeline(
                self.factory.get("/api/v1/seeker/applications/not-a-uuid/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                "not-a-uuid",
            ).status_code,
            400,
        )
        # Cross-seeker -> 404
        self.assertEqual(
            seeker_jobs.application_timeline(
                self.factory.get(f"/api/v1/seeker/applications/{other_app.id}/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(other_app.id),
            ).status_code,
            404,
        )
        # Missing UUID -> 404
        self.assertEqual(
            seeker_jobs.application_timeline(
                self.factory.get(f"/api/v1/seeker/applications/{uuid.uuid4()}/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(uuid.uuid4()),
            ).status_code,
            404,
        )
        # Sanitized 500 on unexpected error
        with patch("api.views.seeker_jobs.build_candidate_timeline", side_effect=RuntimeError("DB_SECRET_TRACE")):
            r500 = seeker_jobs.application_timeline(
                self.factory.get(f"/api/v1/seeker/applications/{app.id}/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
                str(app.id),
            )
        self.assertEqual(r500.status_code, 500)
        self.assertNotIn("DB_SECRET_TRACE", r500.content.decode("utf-8"))

        # Confirm zero DB writes on GET
        with connections["default"].cursor() as _cur:
            pass
        r_ok = seeker_jobs.application_timeline(
            self.factory.get(f"/api/v1/seeker/applications/{app.id}/timeline", HTTP_AUTHORIZATION=f"Bearer {self.tok}"),
            str(app.id),
        )
        self.assertEqual(r_ok.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.updated_at, orig_app_updated)
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(CandidateStageEvent.objects.filter(candidate=cand).count(), 0)

    # ── 3. Fresh submission notifications (MCQ, Coding, AI Interview) ─────────

    def test_submit_mcq_creates_single_neutral_notification_and_dedups_replay(self):
        cand, app = self._create_app(stage="aptitude")
        attempt, raw_tok, _ = issue_round_invitation(cand, self.round_mcq)
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save(update_fields=["mcq_questions_served"])

        payload = {"answers": {str(self.mcq_q.id): "B"}, "idempotency_key": "mcq-idem-1"}
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            r1 = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )
            r2 = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(json.loads(r1.content)["data"]["idempotent_replay"])
        self.assertTrue(json.loads(r2.content)["data"]["idempotent_replay"])

        notifs = list(Notification.objects.filter(seeker=self.seeker))
        self.assertEqual(len(notifs), 1)
        n = notifs[0]
        self.assertEqual(n.type, "status_updated")
        self.assertEqual(n.title, f"Assessment Submitted: {self.round_mcq.name}")
        self.assertEqual(
            n.message,
            f"Your submission for {self.round_mcq.name} has been received and is pending human review.",
        )
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        self.assertNotIn("100", n.title + " " + n.message)
        self.assertNotIn("%", n.title + " " + n.message)

    def test_submit_coding_creates_single_neutral_notification_and_dedups_replay(self):
        cand, app = self._create_app(stage="coding")
        attempt, raw_tok, _ = issue_round_invitation(cand, self.round_coding)

        payload = {
            "submissions": [
                {"slug": "two-sum", "language": "python", "code": "def f(): return 1", "all_passed": True}
            ],
            "idempotency_key": "coding-idem-1",
        }
        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            r1 = round_views.submit_coding(
                self.factory.post(
                    "/api/v1/test/submit-coding",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )
            r2 = round_views.submit_coding(
                self.factory.post(
                    "/api/v1/test/submit-coding",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(json.loads(r2.content)["data"]["idempotent_replay"])

        notifs = list(Notification.objects.filter(seeker=self.seeker))
        self.assertEqual(len(notifs), 1)
        n = notifs[0]
        self.assertEqual(n.type, "status_updated")
        self.assertEqual(n.title, f"Assessment Submitted: {self.round_coding.name}")
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        self.assertNotIn("passed", n.message.lower())
        self.assertNotIn("100", n.title + " " + n.message)

    def test_finalize_interview_creates_single_neutral_notification_and_dedups_replay(self):
        cand, app = self._create_app(stage="ai_interview")
        attempt, raw_tok, _ = issue_round_invitation(cand, self.round_ai)
        attempt.interview_transcript = [{"question_index": 0, "q": "Tell me about Python", "answer_text": "GIL"}]
        attempt.save(update_fields=["interview_transcript"])

        mock_agent = MagicMock()
        mock_agent.generate_interview_summary.return_value = {
            "overall_score": 94,
            "detailed_summary": "SECRET_AI_SUMMARY_94",
            "recommendation": "strong_hire",
            "hiring_likelihood": "very_high",
        }
        payload = {"idempotency_key": "ai-idem-1"}
        with patch("api.views.round_views.InterviewAgent", return_value=mock_agent), patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            r1 = round_views.finalize_interview(
                self.factory.post(
                    "/api/v1/test/finalize-interview",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )
            r2 = round_views.finalize_interview(
                self.factory.post(
                    "/api/v1/test/finalize-interview",
                    data=json.dumps(payload),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(json.loads(r1.content)["data"]["idempotent_replay"])
        self.assertTrue(json.loads(r2.content)["data"]["idempotent_replay"])

        notifs = list(Notification.objects.filter(seeker=self.seeker))
        self.assertEqual(len(notifs), 1)
        n = notifs[0]
        self.assertEqual(n.type, "status_updated")
        self.assertEqual(n.title, f"Assessment Submitted: {self.round_ai.name}")
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        combined = f"{n.title} {n.message}"
        for forbidden in ("94", "SECRET_AI_SUMMARY_94", "strong_hire", "very_high"):
            self.assertNotIn(forbidden, combined)

    def test_submission_notification_failure_does_not_break_submission(self):
        cand, _ = self._create_app(stage="aptitude")
        attempt, raw_tok, _ = issue_round_invitation(cand, self.round_mcq)
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save(update_fields=["mcq_questions_served"])

        with patch("api.views.round_views.Notification.objects.create", side_effect=RuntimeError("notif down")), patch(
            "api.views.round_views.send_round_completed_to_recruiter"
        ):
            r = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps({"answers": {str(self.mcq_q.id): "B"}}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )
        self.assertEqual(r.status_code, 200)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "submitted")

    def test_submission_without_job_application_creates_no_seeker_notification(self):
        cand = Candidate.objects.create(
            session=self.session,
            name="External Candidate",
            email="ext@example.com",
            pipeline_stage="aptitude",
        )
        attempt, raw_tok, _ = issue_round_invitation(cand, self.round_mcq)
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save(update_fields=["mcq_questions_served"])

        with patch("api.views.round_views.send_round_completed_to_recruiter"):
            r = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps({"answers": {str(self.mcq_q.id): "B"}}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {raw_tok}",
                )
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Notification.objects.count(), 0)

    # ── 4. Result release notification (neutral, dedup, safe) ─────────────────

    def test_approve_result_release_creates_single_neutral_notification_and_dedups_replay(self):
        cand, app = self._create_app(stage="aptitude")
        attempt, _, _ = issue_round_invitation(cand, self.round_mcq)
        attempt.status = "submitted"
        attempt.submitted_at = self.base_time + timedelta(hours=1)
        attempt.mcq_score = 87.5
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save()

        mark_attempt_evaluated(
            str(attempt.id),
            actor_email="reviewer@between.indevs.in",
            actor_role="reviewer",
            note="Checked",
        )

        _, replay1 = approve_result_release(
            str(attempt.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="SENSITIVE_FB_XYZ_DO_NOT_PREVIEW",
            include_score=True,
            reason="Verified score",
            idempotency_key="release-idem-1",
        )
        _, replay2 = approve_result_release(
            str(attempt.id),
            actor_email="hm@between.indevs.in",
            actor_role="hiring_manager",
            confirmed=True,
            approved_feedback="SENSITIVE_FB_XYZ_DO_NOT_PREVIEW",
            include_score=True,
            reason="Verified score",
            idempotency_key="release-idem-1",
        )
        self.assertFalse(replay1)
        self.assertTrue(replay2)

        notifs = list(Notification.objects.filter(seeker=self.seeker))
        self.assertEqual(len(notifs), 1)
        n = notifs[0]
        self.assertEqual(n.type, "status_updated")
        self.assertEqual(n.title, f"Result Released: {self.round_mcq.name}")
        self.assertEqual(
            n.message,
            f"Recruiter-approved results for {self.round_mcq.name} are now available in your application.",
        )
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        combined = f"{n.title} {n.message}"
        for forbidden in ("87.5", "87", "SENSITIVE_FB_XYZ_DO_NOT_PREVIEW", "Verified score", "%"):
            self.assertNotIn(forbidden, combined)

    def test_release_notification_failure_preserves_released_state(self):
        cand, _ = self._create_app(stage="aptitude")
        attempt, _, _ = issue_round_invitation(cand, self.round_mcq)
        attempt.status = "submitted"
        attempt.submitted_at = self.base_time + timedelta(hours=1)
        attempt.mcq_score = 72.0
        attempt.mcq_questions_served = [str(self.mcq_q.id)]
        attempt.save()

        mark_attempt_evaluated(
            str(attempt.id),
            actor_email="reviewer@between.indevs.in",
            actor_role="reviewer",
            note="Checked",
        )
        with patch(
            "api.services.assessment_result_release_service.Notification.objects.create",
            side_effect=RuntimeError("notif write failed"),
        ):
            _, replay = approve_result_release(
                str(attempt.id),
                actor_email="hm@between.indevs.in",
                actor_role="hiring_manager",
                confirmed=True,
                approved_feedback="Good work",
                include_score=False,
                idempotency_key="release-fail-notif-1",
            )
        self.assertFalse(replay)
        attempt.refresh_from_db()
        self.assertEqual(attempt.autosaved_payload["_result_release"]["release_state"], "released")
