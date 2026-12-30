"""
Phase 3C.7 — Candidate Notification Security Tests
──────────────────────────────────────────────────
Covers:
1. No AI match score (`match_score`, `match_score_str`, `% Match`, `Match Score`,
   or raw percentage) appears in candidate Notification title or message across
   `forward`, `reject`, and `hire` recruiter actions.
2. No premature `"Shortlisted for"` / `"Congratulations"` / AI-score-driven
   shortlist or rejection wording appears in candidate notifications.
3. Notification wording is invariant across extreme AI match scores (99.9 vs 5.0
   vs None).
4. Duplicate notifications are prevented for repeated identical recruiter-action
   events (`(seeker, type, title, message, link)`), while distinct stage/status
   transitions still emit notifications.
5. No raw assessment tokens, `token_hash`, `token_prefix`, or assessment test
   URLs appear in `Notification.link`, `title`, or `message`.
6. Legitimate recruiter-triggered notifications continue firing with safe
   internal portal links (`/jobs/applications?app_id=...`), proper company/role
   context, zero `NameError` (including empty company name fallback), title
   truncation safety, and resilience when notification persistence fails.
7. Non-platform candidates (no linked `JobApplication`) produce zero seeker
   notifications.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

import json
import unittest
from unittest.mock import patch

from django.db import connections
from django.test import RequestFactory

from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    JobApplication,
    JobSeekerAccount,
    Notification,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.views import candidates as cand_views


class Phase3C7CandidateNotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Acme Labs",
            email="hiring@acme.example",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Acme Key",
            secret_key="sk_test_phase3c7_acme",
            public_key="pk_test_phase3c7_acme",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Drive 3C7",
            job_title="Backend Engineer",
            job_description="Build reliable systems",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Coding", "round_type": "coding", "result_announcement_date": None},
                {"order": 3, "name": "Panel Interview", "round_type": "human_interview", "result_announcement_date": None},
            ],
        )
        self.round_1 = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude", passing_score=60
        )
        self.round_2 = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding", passing_score=60
        )
        self.round_3 = SessionRound.objects.create(
            session=self.session, round_type="human_interview", round_number=3, name="Panel Interview", passing_score=60
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        Notification.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()

    def _create_platform_candidate(self, email="maya@example.com", name="Maya Rao", match_score=87.6, round_index=1):
        cand = Candidate.objects.create(
            session=self.session,
            name=name,
            email=email,
            normalized_email=email.strip().lower(),
            pipeline_stage="applied",
            status="new",
            current_round_index=round_index,
            match_score=match_score,
        )
        seeker = JobSeekerAccount.objects.create(
            full_name=name,
            email=email,
            password_hash="hash",
        )
        app = JobApplication.objects.create(
            seeker=seeker,
            session=self.session,
            candidate=cand,
            status="applied",
        )
        return cand, seeker, app

    def _patch_action(self, session_id, candidate_id, action):
        return self.factory.patch(
            f"/api/v1/sessions/{session_id}/candidates/{candidate_id}/action",
            data=json.dumps({"action": action}),
            content_type="application/json",
            HTTP_X_API_KEY=self.api_key.secret_key,
        )

    def _assert_no_forbidden_terms(self, notif, extra_forbidden=()):
        combined = f"{notif.title} {notif.message}"
        lower = combined.lower()
        for term in (
            "match_score",
            "match_score_str",
            "match score",
            "% match",
            "%",
            "shortlisted for",
            "shortlisted",
            "congratulations",
            "token_hash",
            "token_prefix",
            "access_token",
            "test_link",
        ):
            self.assertNotIn(term, lower, f"Forbidden term {term!r} leaked in notification: {combined!r}")
        for term in extra_forbidden:
            if term:
                self.assertNotIn(str(term), combined, f"Sensitive value leaked in notification: {term!r}")

    def test_forward_notification_is_neutral_and_omits_match_score_and_shortlist_claim(self):
        cand, seeker, app = self._create_platform_candidate(match_score=87.6, round_index=1)
        with patch("api.views.candidates.send_status_update_to_seeker") as mock_email:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, "forward"),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        notifs = list(Notification.objects.filter(seeker=seeker))
        self.assertEqual(len(notifs), 1)
        n = notifs[0]
        self.assertEqual(n.type, "status_updated")
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        self.assertIn("Acme Labs", n.message)
        self.assertIn("Backend Engineer", n.message)
        self.assertIn("Coding", n.message)
        self.assertIn("recruiter", n.message.lower())
        self._assert_no_forbidden_terms(n, extra_forbidden=("87", "88", "87.6", "Aptitude"))
        mock_email.assert_called_once()

    def test_reject_and_hire_notifications_are_neutral_and_omit_match_score(self):
        cand_rej, seeker_rej, app_rej = self._create_platform_candidate(
            email="rej@example.com", name="Rej User", match_score=12.3, round_index=1
        )
        with patch("api.views.candidates.send_status_update_to_seeker"):
            r_rej = cand_views.candidate_action(
                self._patch_action(self.session.id, cand_rej.id, "reject"),
                str(self.session.id),
                str(cand_rej.id),
            )
        self.assertEqual(r_rej.status_code, 200)
        n_rej = Notification.objects.get(seeker=seeker_rej)
        self.assertEqual(n_rej.type, "status_updated")
        self.assertEqual(n_rej.link, f"/jobs/applications?app_id={app_rej.id}")
        self.assertIn("Acme Labs", n_rej.message)
        self.assertIn("Backend Engineer", n_rej.message)
        self.assertIn("recruiter", n_rej.message.lower())
        self.assertIn("Rejected", n_rej.message)
        self._assert_no_forbidden_terms(n_rej, extra_forbidden=("12", "12.3"))

        cand_hire, seeker_hire, app_hire = self._create_platform_candidate(
            email="hire@example.com", name="Hire User", match_score=94.0, round_index=3
        )
        with patch("api.views.candidates.send_status_update_to_seeker"), patch(
            "api.views.candidates.send_offer_letter_email"
        ):
            r_hire = cand_views.candidate_action(
                self._patch_action(self.session.id, cand_hire.id, "hire"),
                str(self.session.id),
                str(cand_hire.id),
            )
        self.assertEqual(r_hire.status_code, 200)
        n_hire = Notification.objects.get(seeker=seeker_hire)
        self.assertEqual(n_hire.type, "status_updated")
        self.assertEqual(n_hire.link, f"/jobs/applications?app_id={app_hire.id}")
        self.assertIn("Acme Labs", n_hire.message)
        self.assertIn("Backend Engineer", n_hire.message)
        self.assertIn("recruiter", n_hire.message.lower())
        self.assertIn("Hired", n_hire.message)
        self._assert_no_forbidden_terms(n_hire, extra_forbidden=("94", "94.0"))

    def test_notification_wording_invariant_across_match_scores(self):
        c_hi, s_hi, _ = self._create_platform_candidate(email="hi@example.com", name="Hi", match_score=99.9, round_index=1)
        c_lo, s_lo, _ = self._create_platform_candidate(email="lo@example.com", name="Lo", match_score=5.0, round_index=1)
        c_no, s_no, _ = self._create_platform_candidate(email="no@example.com", name="No", match_score=None, round_index=1)

        with patch("api.views.candidates.send_status_update_to_seeker"):
            for cand in (c_hi, c_lo, c_no):
                resp = cand_views.candidate_action(
                    self._patch_action(self.session.id, cand.id, "forward"),
                    str(self.session.id),
                    str(cand.id),
                )
                self.assertEqual(resp.status_code, 200)

        n_hi = Notification.objects.get(seeker=s_hi)
        n_lo = Notification.objects.get(seeker=s_lo)
        n_no = Notification.objects.get(seeker=s_no)
        self.assertEqual(n_hi.title, n_lo.title)
        self.assertEqual(n_hi.title, n_no.title)
        self.assertEqual(n_hi.message, n_lo.message)
        self.assertEqual(n_hi.message, n_no.message)

    def test_duplicate_notifications_prevented_and_distinct_stages_allowed(self):
        cand, seeker, app = self._create_platform_candidate(email="dedup@example.com", match_score=72.0, round_index=1)

        # Repeated identical reject action creates only 1 notification.
        with patch("api.views.candidates.send_status_update_to_seeker"):
            r1 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "reject"), str(self.session.id), str(cand.id))
            r2 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "reject"), str(self.session.id), str(cand.id))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 1)

        # Forwarding through two distinct rounds emits one notification per stage update.
        with patch("api.views.candidates.send_status_update_to_seeker"):
            rf1 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "forward"), str(self.session.id), str(cand.id))
            rf2 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "forward"), str(self.session.id), str(cand.id))
        self.assertEqual(rf1.status_code, 200)
        self.assertEqual(rf2.status_code, 200)
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 3)

        # Helper deduplication returns False on repeated exact event.
        dup_link = f"/jobs/applications?app_id={app.id}"
        existing = Notification.objects.filter(seeker=seeker, title__contains="Coding").first()
        self.assertIsNotNone(existing)
        created_again = cand_views._emit_candidate_status_notification(
            seeker=seeker,
            title=existing.title,
            message=existing.message,
            link=dup_link,
        )
        self.assertFalse(created_again)
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 3)

    def test_no_raw_tokens_or_assessment_urls_in_notification(self):
        cand, seeker, app = self._create_platform_candidate(email="tok@example.com", match_score=80.0, round_index=1)
        attempt, raw_token, _ = issue_round_invitation(cand, self.round_2)

        with patch("api.views.candidates.send_status_update_to_seeker"):
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, "forward"),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        n = Notification.objects.get(seeker=seeker)
        self.assertEqual(n.link, f"/jobs/applications?app_id={app.id}")
        self.assertNotIn("http://", n.link.lower())
        self.assertNotIn("https://", n.link.lower())
        self.assertNotIn("/test", n.link.lower())
        self.assertNotIn("token=", n.link.lower())
        self._assert_no_forbidden_terms(
            n,
            extra_forbidden=(
                raw_token,
                attempt.token_hash,
                attempt.token_prefix,
                "http://",
                "https://",
                "/test/",
                "/assessment",
            ),
        )

    def test_notification_failure_does_not_break_candidate_action(self):
        cand, seeker, app = self._create_platform_candidate(email="err@example.com", match_score=65.0, round_index=1)
        with patch("api.views.candidates.Notification.objects.create", side_effect=RuntimeError("db error")), patch(
            "api.views.candidates.send_status_update_to_seeker"
        ) as mock_email:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, "forward"),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        cand.refresh_from_db()
        app.refresh_from_db()
        self.assertEqual(cand.current_round_index, 2)
        self.assertEqual(cand.status, "forwarded")
        self.assertEqual(app.status, "shortlisted")
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 0)
        mock_email.assert_called_once()

    def test_non_platform_candidate_emits_no_notification(self):
        cand = Candidate.objects.create(
            session=self.session,
            name="Direct Upload",
            email="direct@example.com",
            normalized_email="direct@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
            match_score=91.0,
        )
        with patch("api.views.candidates.send_status_update_to_seeker") as mock_email:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, "forward"),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Notification.objects.count(), 0)
        mock_email.assert_not_called()

    def test_empty_company_fallback_and_long_title_truncation_dedup(self):
        self.company.name = ""
        self.company.save(update_fields=["name"])
        self.session.job_title = "Senior Engineer " * 20
        self.session.save(update_fields=["job_title"])
        cand, seeker, _ = self._create_platform_candidate(email="long@example.com", match_score=77.0, round_index=1)

        with patch("api.views.candidates.send_status_update_to_seeker"):
            r1 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "reject"), str(self.session.id), str(cand.id))
            r2 = cand_views.candidate_action(self._patch_action(self.session.id, cand.id, "reject"), str(self.session.id), str(cand.id))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        notifs = list(Notification.objects.filter(seeker=seeker))
        self.assertEqual(len(notifs), 1)
        self.assertLessEqual(len(notifs[0].title), 255)
        self.assertIn("Between Partner", notifs[0].message)
        self._assert_no_forbidden_terms(notifs[0], extra_forbidden=("77",))
