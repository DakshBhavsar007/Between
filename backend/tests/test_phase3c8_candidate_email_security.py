"""
Phase 3C.8 — Candidate Email Communication Security Regression Tests
──────────────────────────────────────────────────────────────────
Covers all 10 Phase 3C.8 scenarios plus path-traversal & round-unlocked checks:

1. Application confirmation email (`send_application_confirmation_to_seeker`
   directly and via `apply_job`) contains NO AI match score, even when a legacy
   caller supplies `match_score=91.5`.
2. Application confirmation does NOT claim or imply a shortlist/selection and
   states that the application is pending hiring-team review.
3. Recruiter-authorized shortlist communication (`candidate_action("forward")`
   and `send_status_update_to_seeker(..., new_status="shortlisted")`) works,
   reflects hiring-team review, omits match scores, and has no leaked `<strong>`
   tags in plain text.
4. Recruiter-authorized rejection communication (`candidate_action("reject")`
   and `send_status_update_to_seeker(..., new_status="rejected", rejection_reason=...)`)
   works, reflects hiring-team decision, omits match scores, and gates
   `rejection_reason` strictly to `rejected`.
5. Legacy `celery_worker.release_round_results` skips cleanly without mutating
   `app.status`, creating `Notification` rows, or sending emails; future
   `result_announcement_date` in `candidate_action` does NOT call
   `release_round_results.apply_async`.
6. Unreleased assessment results cannot reach candidates through email:
   `send_approved_result_email` rejects `release_state != "released"` with 409;
   `approve_result_release` does NOT auto-send email;
   `send_round_score_to_seeker` emits a deprecation warning; and zero active
   call sites remain in `backend/api` or `backend/workers`.
7. Internal AI recommendations (`interview_recommendation`), `interview_summary`,
   `interview_hiring_likelihood`, private `CandidateNote`, and raw invitation
   tokens never appear in candidate email HTML, text, or subject.
8. Duplicate email retry protections remain intact across terminal recruiter
   actions (`reject` / `hire`), `send_approved_result_email` (idempotent replay
   and 409 `email_already_sent`), and email failures do NOT roll back saved
   applications or recruiter decisions.
9. Unknown-delivery state (`httpx.ReadTimeout` -> `outcome="unknown"`) sets
   `email_status="unknown_delivery"`, preserves `release_state="released"`,
   returns HTTP 504, and blocks blind retry with 409 `email_delivery_unknown`.
10. HTML escaping, CRLF header cleaning, and URL scheme validation prevent
    injection across candidate email templates without double-escaping valid
    pre-escaped `&amp;` URLs in `build_between_email_html`.
11. Bonus: `offer_file.name` path traversal stays inside `offer_dir` and never
    leaks server filesystem paths into emails/notifications;
    `send_round_unlocked_to_seeker` uses neutral hiring-team wording.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero real emails,
zero real Zoho HTTP requests).
"""

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import RequestFactory, override_settings
from django.test.client import encode_multipart
from django.utils import timezone
import httpx

from api.models import (
    APIKey,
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
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services import email_service
from api.services.assessment_invitation_service import issue_round_invitation
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    get_release_meta,
    mark_attempt_evaluated,
    send_approved_result_email,
)
from api.services.zeptomail_backend import DEFAULT_ZOHO_CPAAS_API_URL
from api.views import candidates as cand_views
from api.views.seeker_auth import _make_seeker_token

# Stub only agents.interview_agent during import (matches existing Phase 3C tests).
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FAKE_TOKEN = "fake-zoho-secret-token-3c8-000"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"


def _import_celery_worker_preserving_socket():
    """Import workers.celery_worker without leaving socket.getaddrinfo permanently patched."""
    orig_getaddrinfo = socket.getaddrinfo
    try:
        import workers.celery_worker as celery_worker
        return celery_worker
    finally:
        socket.getaddrinfo = orig_getaddrinfo


def _make_mock_httpx_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


class Phase3C8CandidateEmailSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()
        cls._settings_override = override_settings(
            EMAIL_PROVIDER="zeptomail",
            EMAIL_BACKEND=BACKEND_PATH,
            DEFAULT_FROM_EMAIL="Between AI <support@between.indevs.in>",
            ZOHO_CPAAS_API_URL=DEFAULT_ZOHO_CPAAS_API_URL,
            ZOHO_CPAAS_API_KEY=FAKE_TOKEN,
            ZOHO_CPAAS_TIMEOUT=10.0,
            RESULT_EMAIL_STALE_MINUTES=10,
        )
        cls._settings_override.enable()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_settings_override"):
            cls._settings_override.disable()
        super().tearDownClass()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Acme Hiring Labs",
            email="recruiter@acme.example",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Acme Key 3C8",
            secret_key="sk_test_phase3c8_acme",
            public_key="pk_test_phase3c8_acme",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3C.8 Drive",
            job_title="Platform Security Engineer",
            job_description="Build secure hiring workflows",
            status="active",
            inferred_skills=["Python", "Django", "Security"],
            criteria={"location": "Remote, India"},
            rounds=[
                {"order": 1, "name": "Aptitude Screening", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Coding Challenge", "round_type": "coding", "result_announcement_date": None},
                {"order": 3, "name": "AI Technical Interview", "round_type": "interview", "result_announcement_date": None},
            ],
        )
        self.round_1 = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Aptitude Screening", passing_score=60
        )
        self.round_2 = SessionRound.objects.create(
            session=self.session, round_type="coding", round_number=2, name="Coding Challenge", passing_score=60
        )
        self.round_3 = SessionRound.objects.create(
            session=self.session, round_type="interview", round_number=3, name="AI Technical Interview", passing_score=60
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2+2=?",
            options={"A": "4", "B": "5"},
            correct_option="A",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        RecruitmentEmailLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        CandidateNote.objects.all().delete()
        Notification.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _create_seeker(self, email="maya@example.com", name="Maya Rao", skills=None, tier="free"):
        return JobSeekerAccount.objects.create(
            full_name=name,
            email=email,
            password_hash="hash",
            skills=skills if skills is not None else ["Python", "Django", "Security"],
            location="Remote, India",
            resume_data={"total_experience_years": 4, "location": "Remote, India"},
            tier=tier,
        )

    def _create_platform_candidate(
        self,
        email="maya@example.com",
        name="Maya Rao",
        match_score=91.5,
        round_index=1,
    ):
        seeker = self._create_seeker(email=email, name=name)
        cand = Candidate.objects.create(
            session=self.session,
            seeker=seeker,
            name=name,
            email=email,
            normalized_email=email.strip().lower(),
            pipeline_stage="applied",
            status="new",
            current_round_index=round_index,
            match_score=match_score,
        )
        app = JobApplication.objects.create(
            seeker=seeker,
            session=self.session,
            candidate=cand,
            status="applied",
        )
        return cand, seeker, app

    def _patch_action(self, session_id, candidate_id, payload):
        return self.factory.patch(
            f"/api/v1/sessions/{session_id}/candidates/{candidate_id}/action",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_API_KEY=self.api_key.secret_key,
        )

    def _assert_no_match_score(self, *parts, extra_tokens=()):
        combined = "\n".join(str(p or "") for p in parts)
        lower = combined.lower()
        for forbidden in ("match_score", "match score", "% match", "n/a match", *extra_tokens):
            self.assertNotIn(
                str(forbidden).lower(),
                lower,
                f"Forbidden match score token {forbidden!r} leaked in email: {combined!r}",
            )

    def _create_submitted_mcq_attempt(self, cand):
        return ApplicantRoundAttempt.objects.create(
            candidate=cand,
            round=self.round_1,
            access_token=f"tok-mcq-{uuid.uuid4().hex}",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="submitted",
            submitted_at=timezone.now(),
            mcq_questions_served=[str(self.q1.id)],
            mcq_answers={str(self.q1.id): "A"},
            mcq_score=100.0,
            autosaved_payload={"_mcq_correct_count": 1},
        )

    def _create_released_attempt(self, attempt):
        mark_attempt_evaluated(str(attempt.id), "rev@between.indevs.in", "reviewer", "Evaluated cleanly")
        released, _ = approve_result_release(
            str(attempt.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            approved_feedback="Thank you for completing the round. The team reviewed your responses.",
            include_score=False,
            reason="Approved after manual review",
            idempotency_key=f"rel-{attempt.id}",
        )
        return released

    # ── 1 & 2: Application confirmation omits match score & shortlist claims ──

    def test_01_application_confirmation_omits_match_score_direct_and_via_apply_job(self):
        # Direct call with legacy match_score kwargs (float, string, zero)
        for legacy_score in (91.5, "88%", 0):
            with self.subTest(legacy_score=legacy_score):
                with patch("api.services.email_service.send_email", return_value=True) as mock_send:
                    ok = email_service.send_application_confirmation_to_seeker(
                        seeker_email="maya@example.com",
                        seeker_name="Maya Rao",
                        job_title="Platform Security Engineer",
                        company_name="Acme Hiring Labs",
                        match_score=legacy_score,
                        location="Remote, India",
                    )
                self.assertTrue(ok)
                mock_send.assert_called_once()
                kwargs = mock_send.call_args.kwargs
                self._assert_no_match_score(
                    kwargs["subject"],
                    kwargs["html_body"],
                    kwargs["text_body"],
                    extra_tokens=("91.5", "91%", "88%"),
                )

        # Via apply_job endpoint: omits match_score kwarg AND rendered email has none
        seeker = self._create_seeker(email="apply@example.com", name="Apply Candidate")
        token = _make_seeker_token(seeker)
        req = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({"cover_note": "Excited to contribute."}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        with patch("api.views.seeker_jobs.send_application_received_to_company", return_value=True) as mock_comp, patch(
            "api.views.seeker_jobs.send_high_match_alert_to_recruiter", return_value=True
        ), patch("api.services.email_service.send_email", return_value=True) as mock_send, patch(
            "api.views.seeker_jobs.send_application_confirmation_to_seeker",
            wraps=email_service.send_application_confirmation_to_seeker,
        ) as spy_confirm:
            resp = seeker_jobs.apply_job(req, str(self.session.id))

        self.assertEqual(resp.status_code, 201)
        mock_comp.assert_called_once()
        spy_confirm.assert_called_once()
        self.assertNotIn("match_score", spy_confirm.call_args.kwargs)
        mock_send.assert_called_once()
        kwargs = mock_send.call_args.kwargs
        self._assert_no_match_score(kwargs["subject"], kwargs["html_body"], kwargs["text_body"])
        self.assertIn("pending review by the hiring team", kwargs["html_body"].lower())
        self.assertIn("pending review by the hiring team", kwargs["text_body"].lower())

        # Seeker in-app notification is also clean of match score
        seeker_notif = Notification.objects.get(seeker=seeker)
        self._assert_no_match_score(seeker_notif.title, seeker_notif.message)

    def test_02_application_confirmation_does_not_imply_shortlist_or_selection(self):
        with patch("api.services.email_service.send_email", return_value=True) as mock_send:
            ok = email_service.send_application_confirmation_to_seeker(
                seeker_email="maya@example.com",
                seeker_name="Maya Rao",
                job_title="Platform Security Engineer",
                company_name="Acme Hiring Labs",
                match_score=99.0,
                location="Bengaluru",
            )
        self.assertTrue(ok)
        kwargs = mock_send.call_args.kwargs
        combined_lower = f"{kwargs['subject']}\n{kwargs['html_body']}\n{kwargs['text_body']}".lower()
        for forbidden in ("shortlist", "selected", "congratulations", "advanced to", "moved forward", "next round"):
            self.assertNotIn(forbidden, combined_lower)
        self.assertIn("received and is pending review by the hiring team", kwargs["text_body"].lower())

    # ── 3: Recruiter-authorized shortlist communication ──────────────────────

    def test_03_recruiter_shortlist_email_hiring_team_wording_no_score_no_html_in_text(self):
        cand, seeker, _ = self._create_platform_candidate(match_score=94.2, round_index=1)
        with patch("api.services.email_service.send_email", return_value=True) as mock_send, patch(
            "api.views.candidates.send_status_update_to_seeker",
            wraps=email_service.send_status_update_to_seeker,
        ) as spy_status:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "forward"}),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        spy_status.assert_called_once()
        self.assertNotIn("match_score", spy_status.call_args.kwargs)
        self.assertIsNone(spy_status.call_args.kwargs.get("test_link"))
        self.assertEqual(spy_status.call_args.kwargs.get("new_status"), "shortlisted")
        self.assertEqual(spy_status.call_args.kwargs.get("previous_round_name"), "Aptitude Screening")
        self.assertEqual(spy_status.call_args.kwargs.get("current_round_name"), "Coding Challenge")

        mock_send.assert_called_once()
        kwargs = mock_send.call_args.kwargs
        self._assert_no_match_score(
            kwargs["subject"], kwargs["html_body"], kwargs["text_body"], extra_tokens=("94.2", "94%")
        )
        self.assertIn("hiring team has reviewed your application", kwargs["html_body"].lower())
        self.assertIn("hiring team has reviewed your application", kwargs["text_body"].lower())
        # Verify no HTML tags leak into plain-text body
        for tag in ("<strong>", "</strong>", "<p>", "</p>", "<div", "<a "):
            self.assertNotIn(tag, kwargs["text_body"].lower())

        # Direct call with legacy match_score=99.0 still omits match score and leaks no <strong>
        with patch("api.services.email_service.send_email", return_value=True) as mock_direct:
            email_service.send_status_update_to_seeker(
                seeker_email=seeker.email,
                seeker_name=seeker.full_name,
                job_title=self.session.job_title,
                company_name=self.company.name,
                new_status="shortlisted",
                match_score=99.0,
            )
        dk = mock_direct.call_args.kwargs
        self._assert_no_match_score(dk["subject"], dk["html_body"], dk["text_body"], extra_tokens=("99.0", "99%"))
        self.assertIn("hiring team", dk["text_body"].lower())
        self.assertNotIn("<strong>", dk["text_body"].lower())

    # ── 4: Recruiter-authorized rejection communication & reason gating ──────

    def test_04_recruiter_rejection_email_and_rejection_reason_gating(self):
        cand, _, _ = self._create_platform_candidate(email="rej@example.com", match_score=14.2, round_index=1)
        with patch("api.services.email_service.send_email", return_value=True) as mock_send, patch(
            "api.views.candidates.send_status_update_to_seeker",
            wraps=email_service.send_status_update_to_seeker,
        ) as spy_status:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "reject"}),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        spy_status.assert_called_once()
        self.assertNotIn("match_score", spy_status.call_args.kwargs)
        mock_send.assert_called_once()
        rk = mock_send.call_args.kwargs
        self._assert_no_match_score(rk["subject"], rk["html_body"], rk["text_body"], extra_tokens=("14.2", "14%"))
        self.assertIn("hiring team has decided to move forward with other candidates", rk["text_body"].lower())
        self.assertNotIn("<strong>", rk["text_body"].lower())

        # Rejection reason shown strictly for new_status="rejected"
        secret_reason = "ROLE_FILLED_AFTER_FINAL_PANEL"
        with patch("api.services.email_service.send_email", return_value=True) as mock_rej:
            email_service.send_status_update_to_seeker(
                seeker_email="rej@example.com",
                seeker_name="Maya Rao",
                job_title="Platform Security Engineer",
                company_name="Acme Hiring Labs",
                new_status="rejected",
                match_score=22.0,
                rejection_reason=secret_reason,
            )
        self.assertIn(secret_reason, mock_rej.call_args.kwargs["html_body"])
        self.assertIn(secret_reason, mock_rej.call_args.kwargs["text_body"])
        self._assert_no_match_score(
            mock_rej.call_args.kwargs["html_body"],
            mock_rej.call_args.kwargs["text_body"],
            extra_tokens=("22.0", "22%"),
        )

        # Gated out on shortlisted, hired, and unknown statuses
        for non_rejected_status in ("shortlisted", "hired", "under_review", "applied"):
            with self.subTest(status=non_rejected_status):
                with patch("api.services.email_service.send_email", return_value=True) as mock_other:
                    email_service.send_status_update_to_seeker(
                        seeker_email="rej@example.com",
                        seeker_name="Maya Rao",
                        job_title="Platform Security Engineer",
                        company_name="Acme Hiring Labs",
                        new_status=non_rejected_status,
                        rejection_reason=secret_reason,
                    )
                ok = mock_other.call_args.kwargs
                self.assertNotIn(secret_reason, ok["html_body"])
                self.assertNotIn(secret_reason, ok["text_body"])
                self.assertNotIn("<strong>", ok["text_body"].lower())

    # ── 5: Legacy release_round_results task neutralized & unscheduled ───────

    def test_05_legacy_release_round_results_disabled_and_never_scheduled(self):
        cand, seeker, app = self._create_platform_candidate(email="legacy@example.com", match_score=82.0, round_index=1)
        celery_worker = _import_celery_worker_preserving_socket()

        with patch("api.services.email_service.send_status_update_to_seeker") as mock_status_fn, patch(
            "api.services.email_service.send_email"
        ) as mock_send:
            result = celery_worker.release_round_results(str(app.id), "shortlisted")

        self.assertEqual(
            result,
            {"skipped": True, "reason": "legacy_release_round_results_disabled"},
        )
        app.refresh_from_db()
        self.assertEqual(app.status, "applied")
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 0)
        mock_status_fn.assert_not_called()
        mock_send.assert_not_called()

        # Future result_announcement_date in candidate_action must NOT schedule apply_async
        future_iso = (timezone.now() + timedelta(days=5)).isoformat()
        self.session.rounds = [
            {"order": 1, "name": "Aptitude Screening", "round_type": "mcq", "result_announcement_date": future_iso},
            {"order": 2, "name": "Coding Challenge", "round_type": "coding", "result_announcement_date": None},
            {"order": 3, "name": "AI Technical Interview", "round_type": "interview", "result_announcement_date": None},
        ]
        self.session.save(update_fields=["rounds"])

        with patch.object(
            celery_worker.release_round_results, "apply_async", create=True
        ) as mock_apply_async, patch(
            "api.views.candidates.send_status_update_to_seeker"
        ) as mock_email, patch("api.views.candidates.send_offer_letter_email") as mock_offer:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "forward"}),
                str(self.session.id),
                str(cand.id),
            )

        self.assertEqual(resp.status_code, 200)
        mock_apply_async.assert_not_called()
        mock_email.assert_not_called()
        mock_offer.assert_not_called()
        app.refresh_from_db()
        self.assertEqual(app.status, "applied")
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 0)

    # ── 6: Unreleased results blocked & deprecated score email guarded ───────

    def test_06_unreleased_results_blocked_and_deprecated_score_email_warns(self):
        cand, _, _ = self._create_platform_candidate(email="unrel@example.com")
        attempt = self._create_submitted_mcq_attempt(cand)

        # Submitted (pending_evaluation) cannot be emailed
        with patch("api.services.assessment_result_release_service.send_email_with_metadata") as mock_send:
            with self.assertRaises(ResultReleaseError) as ctx_sub:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="try-sub",
                )
        self.assertEqual(ctx_sub.exception.status_code, 409)
        self.assertEqual(ctx_sub.exception.code, "not_released")
        mock_send.assert_not_called()

        # Evaluated (pending_release) cannot be emailed
        mark_attempt_evaluated(str(attempt.id), "rev@between.indevs.in", "reviewer", "Done")
        with patch("api.services.assessment_result_release_service.send_email_with_metadata") as mock_send:
            with self.assertRaises(ResultReleaseError) as ctx_eval:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="try-eval",
                )
        self.assertEqual(ctx_eval.exception.status_code, 409)
        self.assertEqual(ctx_eval.exception.code, "not_released")
        mock_send.assert_not_called()

        # approve_result_release does NOT auto-send email
        with patch("api.services.assessment_result_release_service.send_email_with_metadata") as mock_send:
            released, replay = approve_result_release(
                str(attempt.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                approved_feedback="Manual review complete.",
                include_score=False,
                reason="OK to release",
                idempotency_key="rel-no-auto",
            )
        self.assertFalse(replay)
        self.assertEqual(get_release_meta(released).get("email_status"), "not_sent")
        self.assertEqual(RecruitmentEmailLog.objects.count(), 0)
        mock_send.assert_not_called()

        # Deprecated send_round_score_to_seeker logs a deprecation warning
        with patch("api.services.email_service.send_email", return_value=True), self.assertLogs(
            "api.services.email_service", level="WARNING"
        ) as logs:
            email_service.send_round_score_to_seeker(
                seeker_email="unrel@example.com",
                seeker_name="Maya Rao",
                job_title="Platform Security Engineer",
                company_name="Acme Hiring Labs",
                round_name="Aptitude Screening",
                round_type="mcq",
                score=90.0,
            )
        self.assertTrue(any("Deprecated send_round_score_to_seeker" in line for line in logs.output))

        # Static verification: zero active call sites remain in backend/api or backend/workers
        active_calls = []
        call_pattern = re.compile(r"\bsend_round_score_to_seeker\s*\(")
        for subdir in ("api", "workers"):
            for py_file in (BACKEND_ROOT / subdir).rglob("*.py"):
                for lineno, line in enumerate(py_file.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
                    if "def send_round_score_to_seeker" in line:
                        continue
                    if call_pattern.search(line):
                        active_calls.append(f"{py_file.relative_to(BACKEND_ROOT)}:{lineno}: {line.strip()}")
        self.assertEqual(active_calls, [], f"Unexpected active send_round_score_to_seeker call sites: {active_calls}")

    # ── 7: No internal AI fields, private notes, or raw tokens in emails ─────

    def test_07_internal_ai_notes_and_raw_tokens_never_appear_in_candidate_emails(self):
        cand, seeker, _ = self._create_platform_candidate(email="priv@example.com", match_score=87.3, round_index=1)

        secret_ai_rec = "INTERNAL_AI_REC_REJECT_CONFIDENCE_92"
        secret_ai_summary = "INTERNAL_AI_SUMMARY_HESITANT_ANSWERS_XYZ"
        secret_ai_likelihood = "LOW_HIRING_LIKELIHOOD_SECRET_17"
        secret_note_body = "PRIVATE_RECRUITER_NOTE_COMP_BAND_MISMATCH_404"

        CandidateNote.objects.create(
            candidate=cand,
            note_type="internal",
            body=secret_note_body,
            author_email="hm@between.indevs.in",
            author_role="hiring_manager",
            is_internal=True,
        )

        # Issue a real round invitation so we have a raw token to assert against
        attempt_inv, raw_token, _ = issue_round_invitation(cand, self.round_2)
        attempt_ai = ApplicantRoundAttempt.objects.create(
            candidate=cand,
            round=self.round_3,
            access_token=f"tok-ai-{uuid.uuid4().hex}",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="submitted",
            submitted_at=timezone.now(),
            interview_score=44.0,
            interview_recommendation=secret_ai_rec,
            interview_summary=secret_ai_summary,
            interview_hiring_likelihood=secret_ai_likelihood,
            interview_transcript=[{"role": "assistant", "content": "SECRET_TRANSCRIPT_Q1"}],
        )
        self._create_released_attempt(attempt_ai)

        sensitive_values = (
            secret_ai_rec,
            secret_ai_summary,
            secret_ai_likelihood,
            "SECRET_TRANSCRIPT_Q1",
            secret_note_body,
            raw_token,
            attempt_inv.token_hash,
            attempt_inv.token_prefix,
            attempt_ai.access_token,
            "87.3",
        )

        # A) Approved result email
        with patch(
            "api.services.assessment_result_release_service.send_email_with_metadata",
            return_value={"ok": True, "outcome": "sent", "provider": "zeptomail", "provider_request_id": "req-7", "error": ""},
        ) as mock_res_send:
            _, _, status_code = send_approved_result_email(
                str(attempt_ai.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                idempotency_key="priv-result-key",
            )
        self.assertEqual(status_code, 200)
        res_kwargs = mock_res_send.call_args.kwargs
        res_combined = f"{res_kwargs['subject']}\n{res_kwargs['html_body']}\n{res_kwargs['text_body']}"
        for secret in sensitive_values:
            if secret:
                self.assertNotIn(secret, res_combined, f"Secret leaked in approved result email: {secret!r}")
        # include_score=False -> numeric AI interview score must also stay absent
        self.assertNotIn("44.0", res_combined)
        self.assertNotIn("44%", res_combined)

        # B) Status update email via candidate_action("forward")
        with patch("api.services.email_service.send_email", return_value=True) as mock_status_send:
            resp = cand_views.candidate_action(
                self._patch_action(self.session.id, cand.id, {"action": "forward"}),
                str(self.session.id),
                str(cand.id),
            )
        self.assertEqual(resp.status_code, 200)
        st_kwargs = mock_status_send.call_args.kwargs
        st_combined = f"{st_kwargs['subject']}\n{st_kwargs['html_body']}\n{st_kwargs['text_body']}"
        for secret in sensitive_values:
            if secret:
                self.assertNotIn(secret, st_combined, f"Secret leaked in status update email: {secret!r}")
        self.assertNotIn("token=", st_combined.lower())

        # Double-check all seeker notifications too (result release + stage update)
        notifs = list(Notification.objects.filter(seeker=seeker))
        self.assertEqual(len(notifs), 2)
        for notif in notifs:
            for secret in sensitive_values:
                if secret:
                    self.assertNotIn(secret, f"{notif.title} {notif.message} {notif.link}")

    # ── 8: Duplicate retry protection & non-rollback on email failure ────────

    def test_08_duplicate_protection_and_email_failure_does_not_rollback(self):
        # A) Duplicate reject does not re-send status email or duplicate notification
        cand_rej, seeker_rej, app_rej = self._create_platform_candidate(email="duprej@example.com", round_index=1)
        with patch("api.views.candidates.send_status_update_to_seeker") as mock_status:
            r1 = cand_views.candidate_action(self._patch_action(self.session.id, cand_rej.id, {"action": "reject"}), str(self.session.id), str(cand_rej.id))
            r2 = cand_views.candidate_action(self._patch_action(self.session.id, cand_rej.id, {"action": "reject"}), str(self.session.id), str(cand_rej.id))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(mock_status.call_count, 1)
        self.assertEqual(Notification.objects.filter(seeker=seeker_rej).count(), 1)
        app_rej.refresh_from_db()
        self.assertEqual(app_rej.status, "rejected")

        # B) Duplicate hire does not re-send status or offer emails or duplicate notification
        cand_hire, seeker_hire, app_hire = self._create_platform_candidate(email="duphire@example.com", round_index=3)
        with patch("api.views.candidates.send_status_update_to_seeker") as mock_status, patch(
            "api.views.candidates.send_offer_letter_email"
        ) as mock_offer:
            h1 = cand_views.candidate_action(self._patch_action(self.session.id, cand_hire.id, {"action": "hire"}), str(self.session.id), str(cand_hire.id))
            h2 = cand_views.candidate_action(self._patch_action(self.session.id, cand_hire.id, {"action": "hire"}), str(self.session.id), str(cand_hire.id))
        self.assertEqual(h1.status_code, 200)
        self.assertEqual(h2.status_code, 200)
        self.assertEqual(mock_status.call_count, 1)
        self.assertEqual(mock_offer.call_count, 1)
        self.assertEqual(Notification.objects.filter(seeker=seeker_hire).count(), 1)
        app_hire.refresh_from_db()
        self.assertEqual(app_hire.status, "hired")

        # C) Repeated send_approved_result_email after sent -> replay (same key) or 409 (new key)
        attempt = self._create_submitted_mcq_attempt(cand_rej)
        self._create_released_attempt(attempt)
        with patch(
            "api.services.assessment_result_release_service.send_email_with_metadata",
            return_value={"ok": True, "outcome": "sent", "provider": "zeptomail", "provider_request_id": "req-dup", "error": ""},
        ) as mock_send:
            _, replay1, code1 = send_approved_result_email(
                str(attempt.id), "hm@between.indevs.in", "hiring_manager", confirmed=True, idempotency_key="idem-sent-1"
            )
            payload2, replay2, code2 = send_approved_result_email(
                str(attempt.id), "hm@between.indevs.in", "hiring_manager", confirmed=True, idempotency_key="idem-sent-1"
            )
            with self.assertRaises(ResultReleaseError) as ctx_dup:
                send_approved_result_email(
                    str(attempt.id), "hm@between.indevs.in", "hiring_manager", confirmed=True, idempotency_key="idem-sent-2"
                )
        self.assertFalse(replay1)
        self.assertEqual(code1, 200)
        self.assertTrue(replay2)
        self.assertEqual(code2, 200)
        self.assertTrue(payload2.get("idempotent_replay"))
        self.assertEqual(ctx_dup.exception.status_code, 409)
        self.assertEqual(ctx_dup.exception.code, "email_already_sent")
        self.assertEqual(mock_send.call_count, 1)

        # D) Email failure in apply_job does NOT roll back saved application
        # (use a fresh active session because hire in (B) marked self.session completed)
        apply_session = Session.objects.create(
            company=self.company,
            name="Phase 3C.8 Active Apply Drive",
            job_title="Application Security Engineer",
            job_description="Secure applications",
            status="active",
            inferred_skills=["Python", "Django"],
            criteria={"location": "Remote"},
            rounds=[{"order": 1, "name": "Screening", "round_type": "mcq", "result_announcement_date": None}],
        )
        new_seeker = self._create_seeker(email="mailfail_apply@example.com", name="Mail Fail Apply", tier="free")
        token = _make_seeker_token(new_seeker)
        req = self.factory.post(
            f"/api/v1/seeker/jobs/{apply_session.id}/apply",
            data=json.dumps({"cover_note": "Resilient apply"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        with patch("api.views.seeker_jobs.send_application_received_to_company", side_effect=RuntimeError("SMTP down")), patch(
            "api.views.seeker_jobs.send_application_confirmation_to_seeker", side_effect=RuntimeError("SMTP down")
        ):
            r_apply = seeker_jobs.apply_job(req, str(apply_session.id))
        self.assertEqual(r_apply.status_code, 201)
        self.assertTrue(JobApplication.objects.filter(seeker=new_seeker, session=apply_session).exists())

        # E) Email failure in candidate_action does NOT roll back saved recruiter decision
        cand_fail, _, app_fail = self._create_platform_candidate(email="mailfail_act@example.com", round_index=1)
        with patch("api.views.candidates.send_status_update_to_seeker", side_effect=RuntimeError("SMTP down")):
            r_fwd = cand_views.candidate_action(
                self._patch_action(self.session.id, cand_fail.id, {"action": "forward"}),
                str(self.session.id),
                str(cand_fail.id),
            )
        self.assertEqual(r_fwd.status_code, 200)
        cand_fail.refresh_from_db()
        app_fail.refresh_from_db()
        self.assertEqual(cand_fail.current_round_index, 2)
        self.assertEqual(cand_fail.status, "forwarded")
        self.assertEqual(app_fail.status, "shortlisted")

    # ── 9: Unknown-delivery state blocks blind retry ─────────────────────────

    def test_09_unknown_delivery_timeout_blocks_blind_retry(self):
        cand, _, _ = self._create_platform_candidate(email="timeout@example.com")
        attempt = self._create_submitted_mcq_attempt(cand)
        self._create_released_attempt(attempt)

        mock_client = _make_mock_httpx_client(side_effect=httpx.ReadTimeout("provider read timeout"))
        with patch("api.services.zeptomail_backend.httpx.Client", return_value=mock_client):
            result, replay, http_status = send_approved_result_email(
                str(attempt.id),
                "hm@between.indevs.in",
                "hiring_manager",
                confirmed=True,
                idempotency_key="timeout-key-1",
            )

        self.assertFalse(replay)
        self.assertEqual(http_status, 504)
        self.assertEqual(result["email_status"], "unknown_delivery")
        self.assertEqual(result["release_state"], "released")
        self.assertEqual(mock_client.post.call_count, 1)

        attempt.refresh_from_db()
        meta = get_release_meta(attempt)
        self.assertEqual(meta["release_state"], "released")
        self.assertEqual(meta["email_status"], "unknown_delivery")
        log_row = RecruitmentEmailLog.objects.get(attempt=attempt)
        self.assertEqual(log_row.status, "failed")
        self.assertEqual(log_row.metadata.get("delivery_outcome"), "unknown")

        # Blind retry is strictly blocked with 409 and zero outbound calls
        retry_client = _make_mock_httpx_client()
        with patch("api.services.zeptomail_backend.httpx.Client", return_value=retry_client):
            with self.assertRaises(ResultReleaseError) as ctx:
                send_approved_result_email(
                    str(attempt.id),
                    "hm@between.indevs.in",
                    "hiring_manager",
                    confirmed=True,
                    idempotency_key="timeout-key-2",
                )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "email_delivery_unknown")
        self.assertEqual(retry_client.post.call_count, 0)

    # ── 10: HTML escaping, CRLF header cleaning, URL safety & no double-escape

    def test_10_html_escaping_header_cleaning_url_safety_and_no_double_escape(self):
        xss_script = "<script>alert(1)</script>"
        xss_attr = '"><img src=x onerror=alert(1)>'
        amp_company = "O'Brien & Co"
        crlf_title = "Engineer\r\nBcc: evil@example.com"

        def _assert_safe_rendered(kwargs, expect_escaped_company=True):
            subj = kwargs["subject"]
            html_body = kwargs["html_body"]
            self.assertNotIn("\r", subj)
            self.assertNotIn("\n", subj)
            self.assertNotIn("<script>", html_body.lower())
            self.assertNotIn("<img ", html_body.lower())
            self.assertNotIn('"><img', html_body.lower())
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_body)
            if expect_escaped_company:
                self.assertIn("O&#x27;Brien &amp; Co", html_body)

        # A) Application confirmation escaping + CRLF
        with patch("api.services.email_service.send_email", return_value=True) as mock_send:
            email_service.send_application_confirmation_to_seeker(
                seeker_email="xss@example.com",
                seeker_name=xss_script,
                job_title=crlf_title,
                company_name=amp_company,
                location=xss_attr,
            )
        _assert_safe_rendered(mock_send.call_args.kwargs)
        self.assertIn("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;", mock_send.call_args.kwargs["html_body"])

        # B) Status update escaping + CRLF + unsafe URL rejection
        for bad_url in (
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "&#106;avascript:alert(1)",
            "//evil.example/phish",
        ):
            with self.subTest(bad_url=bad_url):
                with patch("api.services.email_service.send_email", return_value=True) as mock_send:
                    email_service.send_status_update_to_seeker(
                        seeker_email="xss@example.com",
                        seeker_name=xss_script,
                        job_title=crlf_title,
                        company_name=amp_company,
                        new_status="rejected",
                        current_round_name=xss_attr,
                        rejection_reason=xss_script,
                        test_link=bad_url,
                    )
                kw = mock_send.call_args.kwargs
                _assert_safe_rendered(kw)
                self.assertNotIn('href="javascript:', kw["html_body"].lower())
                self.assertNotIn('href="data:', kw["html_body"].lower())
                self.assertNotIn("&#106;avascript:", kw["html_body"].lower())
                self.assertNotIn('href="//evil.example', kw["html_body"].lower())
                self.assertIn("/jobs/applications", kw["html_body"])

        # C) Offer letter email escaping + CRLF + unsafe onboarding link
        with patch("api.services.email_service.send_email", return_value=True) as mock_send:
            email_service.send_offer_letter_email(
                to_email="xss@example.com",
                seeker_name=xss_script,
                job_title=crlf_title,
                company_name=amp_company,
                salary=xss_attr,
                onboarding_link="javascript:alert(1)",
            )
        _assert_safe_rendered(mock_send.call_args.kwargs)
        self.assertNotIn("javascript:alert(1)", mock_send.call_args.kwargs["html_body"].lower())

        # D) build_between_email_html drops unsafe schemes & preserves valid &amp; without double-escaping
        for bad_cta in (
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "&#106;avascript:alert(1)",
        ):
            rendered_bad = email_service.build_between_email_html(
                title="Test",
                body_content_html="<p>Hello</p>",
                cta_text="Click",
                cta_url=bad_cta,
            )
            self.assertNotIn("href=", rendered_bad.replace('href="mailto:support@between.indevs.in"', ""))

        valid_preescaped = "https://between.indevs.in/jobs/applications?tab=active&amp;page=2"
        rendered_good = email_service.build_between_email_html(
            title="Test",
            body_content_html="<p>Hello</p>",
            cta_text="Open",
            cta_url=valid_preescaped,
        )
        self.assertIn(f'href="{valid_preescaped}"', rendered_good)
        self.assertNotIn("&amp;amp;", rendered_good)

    # ── Bonus A: Offer file path traversal sanitized & never exposed ─────────

    def test_bonus_offer_file_traversal_contained_and_path_not_exposed(self):
        cand, seeker, app = self._create_platform_candidate(email="offer@example.com", round_index=3)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
                upload = SimpleUploadedFile(
                    "../../evil.pdf",
                    b"%PDF-1.4 benign test offer",
                    content_type="application/pdf",
                )
                body = encode_multipart(
                    "BoUnDaRyStRiNg",
                    {"action": "hire", "offer_letter": upload},
                )
                req = self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{cand.id}/action",
                    data=body,
                    content_type="multipart/form-data; boundary=BoUnDaRyStRiNg",
                    HTTP_X_API_KEY=self.api_key.secret_key,
                )
                # Ensure Django parses multipart PATCH cleanly just as clients send it
                with patch("api.services.email_service.send_email", return_value=True) as mock_send:
                    resp = cand_views.candidate_action(req, str(self.session.id), str(cand.id))

            self.assertEqual(resp.status_code, 200)
            app.refresh_from_db()
            self.assertTrue(app.offer_letter_path)

            offer_dir = os.path.abspath(os.path.join(tmp_dir, "offer_letters"))
            saved_abs = os.path.abspath(app.offer_letter_path)
            self.assertEqual(os.path.commonpath([offer_dir, saved_abs]), offer_dir)
            self.assertTrue(os.path.basename(saved_abs).endswith("_evil.pdf"))
            self.assertFalse(os.path.exists(os.path.join(tmp_dir, "evil.pdf")))

            # Neither status email, offer email, nor notification reveals filesystem paths
            self.assertEqual(mock_send.call_count, 2)
            for call in mock_send.call_args_list:
                blob = f"{call.kwargs['subject']}\n{call.kwargs['html_body']}\n{call.kwargs['text_body']}"
                self.assertNotIn(app.offer_letter_path, blob)
                self.assertNotIn("offer_letters", blob)
                self.assertNotIn("evil.pdf", blob)
                self.assertNotIn(tmp_dir, blob)

            notif = Notification.objects.get(seeker=seeker)
            nblob = f"{notif.title}\n{notif.message}\n{notif.link}"
            self.assertNotIn(app.offer_letter_path, nblob)
            self.assertNotIn("evil.pdf", nblob)

    # ── Bonus B: send_round_unlocked_to_seeker uses neutral wording ──────────

    def test_bonus_round_unlocked_uses_neutral_hiring_team_wording(self):
        with patch("api.services.email_service.send_email", return_value=True) as mock_send:
            ok = email_service.send_round_unlocked_to_seeker(
                seeker_email="unlocked@example.com",
                seeker_name="<script>alert(1)</script>",
                job_title="Platform\r\nBcc: evil@example.com",
                company_name="O'Brien & Co",
                round_name="Coding Challenge",
                round_type="coding",
                test_link="javascript:alert(1)",
            )
        self.assertTrue(ok)
        kw = mock_send.call_args.kwargs
        combined_lower = f"{kw['subject']}\n{kw['html_body']}\n{kw['text_body']}".lower()
        for forbidden in ("shortlisted", "congratulations", "selected", "passed", "match score"):
            self.assertNotIn(forbidden, combined_lower)
        self.assertIn("the hiring team has unlocked a new assessment round", kw["text_body"].lower())
        self.assertNotIn("\r", kw["subject"])
        self.assertNotIn("\n", kw["subject"])
        self.assertNotIn("<script>", kw["html_body"].lower())
        self.assertIn("O&#x27;Brien &amp; Co", kw["html_body"])
        self.assertNotIn("javascript:alert(1)", kw["html_body"].lower())
