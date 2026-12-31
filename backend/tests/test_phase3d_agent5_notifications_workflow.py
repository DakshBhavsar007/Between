"""
Phase 3D Agent 5 — Notifications, Deduplication & Candidate Workflow Tests
─────────────────────────────────────────────────────────────────────────
Covers:
1. `notify_followers_of_new_job`:
   - Deduplicates repeated invocations (1 Notification + 1 email per follower).
   - Deduplicates duplicate seeker rows in `seekers_list` (by `seeker.id`).
   - Excludes inactive followers and non-followers.
   - Leaks zero match scores, thresholds, AI recommendations, internal notes, or tokens.
   - Logs zero raw `seeker.email`, zero raw exception strings, and emits no print() noise.
2. `candidates.py`:
   - All 7 sanitized HTTP 500 catch-alls (`list_candidates`, `get_candidate`,
     `candidate_action`, `bulk_reject`, `list_candidates_no_session`,
     `get_candidate_no_session`, `candidate_clusters`) return
     `"An internal error occurred."` and never leak raw exception strings or logs.
3. `apply_job`:
   - Atomically creates linked `Candidate` + `JobApplication` + initial
     `CandidateStageEvent` (`pipeline_stage="applied"`, `to_stage="applied"`).
   - Normalizes email and phone on `Candidate`.
   - Emits a single neutral seeker notification (no match score / shortlist claim).
   - Duplicate apply returns 400 and creates zero extra rows/notifications.
   - Never auto-rejects or auto-shortlists regardless of `min_match_score`.
   - Rolls back completely when `CandidateStageEvent.objects.create` fails.
4. `accept_offer`:
   - Candidate-specific (other seeker gets 404).
   - Rejects ineligible applications (400).
   - Idempotent (`already_accepted=False` then `already_accepted=True`).
   - Leaves `session.status == "active"`.
5. Seeker GET endpoints (`list_jobs`, `job_detail`, `my_applications`,
   `application_detail`, `application_timeline`, `get_saved_jobs`,
   `get_notifications`):
   - Strictly read-only (zero DB mutations, zero result releases, zero emails),
     even with a past `result_announcement_date` and repeated `get_notifications` polls.
6. Future `result_announcement_date` deferral & deleted-candidate exclusions
   in `candidates.py` remain intact.
7. `release_round_results` Celery task stays disabled (`skipped=True`, zero side effects).

Runs strictly against isolated in-memory SQLite (`:memory:`).
"""

from contextlib import redirect_stdout
from datetime import timedelta
import io
import json
import logging
import socket
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.db import connections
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
    Notification,
    SavedJob,
    Session,
    SessionRound,
)
from api.services import notification_service
from api.views import candidates as cand_views
from api.views.seeker_auth import _make_seeker_token

_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


def _import_celery_worker_preserving_socket():
    orig_getaddrinfo = socket.getaddrinfo
    try:
        import workers.celery_worker as celery_worker
        return celery_worker
    finally:
        socket.getaddrinfo = orig_getaddrinfo


class _ListLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        msg = record.getMessage()
        if record.exc_info:
            formatter = logging.Formatter()
            msg = f"{msg}\n{formatter.formatException(record.exc_info)}"
        self.messages.append(msg)


class Phase3DAgent5NotificationsWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        conn = connections["default"]
        if conn.vendor != "sqlite" or conn.settings_dict.get("NAME") != ":memory:":
            raise unittest.SkipTest("Must run strictly under isolated SQLite :memory: override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Helios Systems",
            email="recruiting@helios.example",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Helios Key",
            secret_key="sk_test_phase3d_agent5_helios",
            public_key="pk_test_phase3d_agent5_helios",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Drive 3D5",
            job_title="Platform Engineer",
            job_description="Build distributed services",
            status="active",
            criteria={"min_match_score": 95, "required_skills": ["Rust", "Kubernetes"]},
            inferred_skills=["Rust", "Kubernetes"],
            rounds=[
                {"order": 1, "name": "Screening", "round_type": "mcq", "result_announcement_date": None},
                {"order": 2, "name": "Final Interview", "round_type": "human_interview", "result_announcement_date": None},
            ],
        )
        self.round_1 = SessionRound.objects.create(
            session=self.session, round_type="mcq", round_number=1, name="Screening", passing_score=60
        )
        self.round_2 = SessionRound.objects.create(
            session=self.session, round_type="human_interview", round_number=2, name="Final Interview", passing_score=60
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        SavedJob.objects.all().delete()
        Notification.objects.all().delete()
        conn = connections["default"]
        if conn.vendor == "sqlite":
            with conn.cursor() as cur:
                cur.execute(f"DELETE FROM {CandidateStageEvent._meta.db_table}")
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()

    def _make_seeker(
        self,
        email="alice@example.com",
        name="Alice Verma",
        phone="+1 (555) 234-5678",
        is_active=True,
        followed_companies=None,
        skills=None,
        with_resume=True,
    ):
        resume_data = {"total_experience_years": 3} if with_resume else {}
        if followed_companies is not None:
            resume_data["followed_companies"] = followed_companies
        return JobSeekerAccount.objects.create(
            full_name=name,
            email=email,
            password_hash="hash",
            phone=phone,
            location="Remote",
            skills=skills if skills is not None else ["Python"],
            resume_data=resume_data,
            is_active=is_active,
        )

    def _auth_seeker(self, seeker):
        return f"Bearer {_make_seeker_token(seeker)}"

    def _capture_logger(self, logger_name):
        target = logging.getLogger(logger_name)
        handler = _ListLogHandler()
        orig_level = target.level
        target.addHandler(handler)
        target.setLevel(logging.INFO)
        return target, handler, orig_level

    # ── 1. Follower notification deduplication & log sanitization ─────────────

    def test_notify_followers_deduplicates_repeat_and_duplicate_seeker_ids(self):
        cid = str(self.company.id)
        follower = self._make_seeker(email="follower.one@example.com", followed_companies=[cid])
        inactive = self._make_seeker(email="inactive.one@example.com", is_active=False, followed_companies=[cid])
        other = self._make_seeker(email="other.one@example.com", followed_companies=["other-company-id"])

        stdout_buf = io.StringIO()
        target_logger, handler, orig_level = self._capture_logger(notification_service.logger.name)
        try:
            with patch.object(
                notification_service,
                "send_new_job_notification_to_follower",
                return_value=True,
            ) as mock_email, redirect_stdout(stdout_buf):
                # Force duplicate seeker rows to test seeker.id dedup explicitly
                orig_filter = JobSeekerAccount.objects.filter

                def dup_filter(*args, **kwargs):
                    if "resume_data__followed_companies__contains" in kwargs:
                        return [follower, follower]
                    return orig_filter(*args, **kwargs)

                with patch.object(JobSeekerAccount.objects, "filter", side_effect=dup_filter):
                    notification_service.notify_followers_of_new_job(self.session)
                    notification_service.notify_followers_of_new_job(self.session)
        finally:
            target_logger.removeHandler(handler)
            target_logger.setLevel(orig_level)

        self.assertEqual(Notification.objects.filter(seeker=follower, type="new_match").count(), 1)
        self.assertEqual(Notification.objects.filter(seeker=inactive).count(), 0)
        self.assertEqual(Notification.objects.filter(seeker=other).count(), 0)
        self.assertEqual(mock_email.call_count, 1)

        notif = Notification.objects.get(seeker=follower)
        combined = f"{notif.title} {notif.message} {notif.link}".lower()
        for forbidden in ("match_score", "match score", "%", "threshold", "recommendation", "internal", "token", "min_match_score"):
            self.assertNotIn(forbidden, combined)
        self.assertEqual(notif.link, f"/jobs/{self.session.id}")

        self.assertEqual(stdout_buf.getvalue(), "")
        joined_logs = "\n".join(handler.messages)
        self.assertNotIn("follower.one@example.com", joined_logs)

    def test_notify_followers_sanitizes_exception_and_email_logs(self):
        cid = str(self.company.id)
        follower = self._make_seeker(email="secret.follower@example.com", followed_companies=[cid])
        secret_err = "SECRET_SMTP_PASS_999 for secret.follower@example.com"

        target_logger, handler, orig_level = self._capture_logger(notification_service.logger.name)
        try:
            with patch.object(
                JobSeekerAccount.objects,
                "filter",
                side_effect=lambda *a, **kw: (
                    (_ for _ in ()).throw(RuntimeError(secret_err))
                    if "resume_data__followed_companies__contains" in kw
                    else JobSeekerAccount.objects.all().filter(*a, **kw)
                ),
            ), patch.object(
                Notification.objects,
                "create",
                side_effect=ValueError(secret_err),
            ), patch.object(
                notification_service,
                "send_new_job_notification_to_follower",
                side_effect=ConnectionError(secret_err),
            ) as mock_mail_on_db_fail:
                notification_service.notify_followers_of_new_job(self.session)
                mock_mail_on_db_fail.assert_not_called()

            # Separate call where notification creation succeeds so email-failure logging is verified
            with patch.object(
                notification_service,
                "send_new_job_notification_to_follower",
                side_effect=ConnectionError(secret_err),
            ):
                notification_service.notify_followers_of_new_job(self.session)
        finally:
            target_logger.removeHandler(handler)
            target_logger.setLevel(orig_level)

        joined_logs = "\n".join(handler.messages)
        self.assertNotIn("secret.follower@example.com", joined_logs)
        self.assertNotIn("SECRET_SMTP_PASS_999", joined_logs)
        self.assertIn("RuntimeError", joined_logs)
        self.assertIn("ValueError", joined_logs)
        self.assertIn("ConnectionError", joined_logs)
        self.assertIn(str(follower.id), joined_logs)

    def test_notify_followers_no_company_is_noop(self):
        mock_session = MagicMock()
        mock_session.company = None
        with patch.object(notification_service, "send_new_job_notification_to_follower") as mock_email:
            notification_service.notify_followers_of_new_job(mock_session)
        self.assertEqual(Notification.objects.count(), 0)
        mock_email.assert_not_called()

    # ── 2. candidates.py: all 7 sanitized HTTP 500 catch-alls ─────────────────

    def test_candidates_all_seven_500_handlers_sanitized(self):
        cand = Candidate.objects.create(
            session=self.session,
            name="Error Test Cand",
            email="errcand@example.com",
            status="new",
            current_round_index=1,
        )
        secret_msg = "DB_SECRET_LEAK_TOKEN_3D5_XYZ"
        api_hdr = {"HTTP_X_API_KEY": self.api_key.secret_key}

        cases = [
            (
                "list_candidates",
                cand_views.list_candidates,
                self.factory.get(f"/api/v1/sessions/{self.session.id}/candidates", **api_hdr),
                (str(self.session.id),),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "get_candidate",
                cand_views.get_candidate,
                self.factory.get(f"/api/v1/sessions/{self.session.id}/candidates/{cand.id}", **api_hdr),
                (str(self.session.id), str(cand.id)),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "candidate_action",
                cand_views.candidate_action,
                self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{cand.id}/action",
                    data=json.dumps({"action": "forward"}),
                    content_type="application/json",
                    **api_hdr,
                ),
                (str(self.session.id), str(cand.id)),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "bulk_reject",
                cand_views.bulk_reject,
                self.factory.delete(
                    f"/api/v1/sessions/{self.session.id}/candidates/bulk-reject",
                    data=json.dumps({"candidate_ids": [str(cand.id)]}),
                    content_type="application/json",
                    **api_hdr,
                ),
                (str(self.session.id),),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "list_candidates_no_session",
                cand_views.list_candidates_no_session,
                self.factory.get("/api/v1/candidates", **api_hdr),
                (),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "get_candidate_no_session",
                cand_views.get_candidate_no_session,
                self.factory.get(f"/api/v1/candidates/{cand.id}", **api_hdr),
                (str(cand.id),),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
            (
                "candidate_clusters",
                cand_views.candidate_clusters,
                self.factory.get(f"/api/v1/sessions/{self.session.id}/candidate-clusters", **api_hdr),
                (str(self.session.id),),
                patch.object(Candidate.objects, "filter", side_effect=RuntimeError(secret_msg)),
            ),
        ]

        target_logger, handler, orig_level = self._capture_logger(cand_views.logger.name)
        try:
            for name, view_fn, req, args, ctx in cases:
                with self.subTest(handler=name):
                    with ctx:
                        resp = view_fn(req, *args)
                    self.assertEqual(resp.status_code, 500)
                    body = json.loads(resp.content)
                    self.assertEqual(body.get("error"), "An internal error occurred.")
                    raw_text = resp.content.decode("utf-8")
                    self.assertNotIn(secret_msg, raw_text)
                    self.assertNotIn("Server error:", raw_text)
        finally:
            target_logger.removeHandler(handler)
            target_logger.setLevel(orig_level)

        joined_logs = "\n".join(handler.messages)
        self.assertNotIn(secret_msg, joined_logs)
        self.assertEqual(joined_logs.count("RuntimeError"), 7)

    # ── 3. apply_job atomic creation, normalization & no auto-reject ──────────

    def test_apply_job_atomic_normalized_neutral_and_no_auto_reject(self):
        seeker = self._make_seeker(
            email="  Alice.Verma+tag@Example.COM  ",
            name="Alice Verma",
            phone="+1 (555) 234-5678",
            skills=[],  # intentionally fails min_match_score=95
        )
        req = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({"cover_note": "Excited to contribute"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker),
        )
        with patch.object(seeker_jobs, "send_application_received_to_company"), patch.object(
            seeker_jobs, "send_application_confirmation_to_seeker"
        ), patch.object(seeker_jobs, "send_high_match_alert_to_recruiter"):
            resp = seeker_jobs.apply_job(req, str(self.session.id))

        self.assertEqual(resp.status_code, 201)
        cand = Candidate.objects.get(session=self.session, seeker=seeker)
        app = JobApplication.objects.get(session=self.session, seeker=seeker)
        events = list(CandidateStageEvent.objects.filter(candidate=cand))

        self.assertEqual(app.candidate_id, cand.id)
        self.assertEqual(cand.normalized_email, "alice.verma+tag@example.com")
        self.assertEqual(cand.normalized_phone, "15552345678")
        # No auto-reject / auto-shortlist despite high min_match_score=95 and 0 skills
        self.assertEqual(cand.status, "new")
        self.assertEqual(cand.pipeline_stage, "applied")
        self.assertEqual(app.status, "applied")

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].from_stage, "")
        self.assertEqual(events[0].to_stage, "applied")
        self.assertEqual(events[0].actor_type, "candidate")

        seeker_notifs = list(Notification.objects.filter(seeker=seeker))
        self.assertEqual(len(seeker_notifs), 1)
        notif_text = f"{seeker_notifs[0].title} {seeker_notifs[0].message}".lower()
        self.assertNotIn("match score", notif_text)
        self.assertNotIn("%", notif_text)
        self.assertNotIn("shortlist", notif_text)

        # Duplicate application rejected cleanly with zero extra notifications/rows
        dup_req = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({"cover_note": "Duplicate"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker),
        )
        with patch.object(seeker_jobs, "send_application_received_to_company") as m_comp, patch.object(
            seeker_jobs, "send_application_confirmation_to_seeker"
        ) as m_seek:
            dup_resp = seeker_jobs.apply_job(dup_req, str(self.session.id))
        self.assertEqual(dup_resp.status_code, 400)
        self.assertEqual(Candidate.objects.filter(session=self.session).count(), 1)
        self.assertEqual(JobApplication.objects.filter(session=self.session).count(), 1)
        self.assertEqual(CandidateStageEvent.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(seeker=seeker).count(), 1)
        m_comp.assert_not_called()
        m_seek.assert_not_called()

    def test_apply_job_rolls_back_on_stage_event_failure(self):
        seeker = self._make_seeker(email="rollback@example.com")
        req = self.factory.post(
            f"/api/v1/seeker/jobs/{self.session.id}/apply",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker),
        )
        secret_err = "ROLLBACK_SECRET_ERR_3D5"
        target_logger, handler, orig_level = self._capture_logger(seeker_jobs.logger.name)
        try:
            with patch.object(
                CandidateStageEvent.objects, "create", side_effect=RuntimeError(secret_err)
            ), patch.object(
                seeker_jobs, "send_application_received_to_company"
            ) as m_comp, patch.object(
                seeker_jobs, "send_application_confirmation_to_seeker"
            ) as m_seek:
                resp = seeker_jobs.apply_job(req, str(self.session.id))
        finally:
            target_logger.removeHandler(handler)
            target_logger.setLevel(orig_level)

        self.assertEqual(resp.status_code, 500)
        self.assertEqual(json.loads(resp.content).get("error"), "An internal error occurred.")
        self.assertEqual(Candidate.objects.count(), 0)
        self.assertEqual(JobApplication.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)
        m_comp.assert_not_called()
        m_seek.assert_not_called()
        self.assertNotIn(secret_err, "\n".join(handler.messages))

    # ── 4. accept_offer: candidate-specific, idempotent, session stays active ─

    def test_accept_offer_candidate_specific_idempotent_and_preserves_session(self):
        seeker_a = self._make_seeker(email="offer.a@example.com", name="Offer A")
        seeker_b = self._make_seeker(email="offer.b@example.com", name="Offer B")
        cand_a = Candidate.objects.create(
            session=self.session,
            seeker=seeker_a,
            name=seeker_a.full_name,
            email=seeker_a.email,
            pipeline_stage="offer",
            status="new",
            current_round_index=2,
        )
        app_a = JobApplication.objects.create(
            seeker=seeker_a, session=self.session, candidate=cand_a, status="applied"
        )
        cand_inelig = Candidate.objects.create(
            session=self.session,
            seeker=seeker_b,
            name=seeker_b.full_name,
            email=seeker_b.email,
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        app_b = JobApplication.objects.create(
            seeker=seeker_b, session=self.session, candidate=cand_inelig, status="applied"
        )

        # Cross-seeker forbidden (404)
        cross_req = self.factory.post(
            f"/api/v1/seeker/applications/{app_a.id}/accept-offer",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker_b),
        )
        self.assertEqual(seeker_jobs.accept_offer(cross_req, str(app_a.id)).status_code, 404)
        app_a.refresh_from_db()
        self.assertFalse(app_a.accepted_terms)

        # Ineligible application rejected (400)
        inelig_req = self.factory.post(
            f"/api/v1/seeker/applications/{app_b.id}/accept-offer",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker_b),
        )
        self.assertEqual(seeker_jobs.accept_offer(inelig_req, str(app_b.id)).status_code, 400)

        # First valid accept
        req1 = self.factory.post(
            f"/api/v1/seeker/applications/{app_a.id}/accept-offer",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker_a),
        )
        resp1 = seeker_jobs.accept_offer(req1, str(app_a.id))
        self.assertEqual(resp1.status_code, 200)
        d1 = json.loads(resp1.content)["data"]
        self.assertTrue(d1["accepted"])
        self.assertFalse(d1["already_accepted"])

        # Repeated accept is idempotent
        req2 = self.factory.post(
            f"/api/v1/seeker/applications/{app_a.id}/accept-offer",
            HTTP_AUTHORIZATION=self._auth_seeker(seeker_a),
        )
        resp2 = seeker_jobs.accept_offer(req2, str(app_a.id))
        self.assertEqual(resp2.status_code, 200)
        d2 = json.loads(resp2.content)["data"]
        self.assertTrue(d2["accepted"])
        self.assertTrue(d2["already_accepted"])

        self.session.refresh_from_db()
        self.assertEqual(self.session.status, "active")

    # ── 5. All seeker GET endpoints are 100% read-only ────────────────────────

    def test_all_seeker_get_endpoints_are_read_only(self):
        # Set a past result_announcement_date to prove GETs never release results
        past_dt = (timezone.now() - timedelta(days=2)).isoformat()
        self.session.rounds = [
            {"order": 1, "name": "Screening", "round_type": "mcq", "result_announcement_date": past_dt},
            {"order": 2, "name": "Final Interview", "round_type": "human_interview", "result_announcement_date": past_dt},
        ]
        self.session.save(update_fields=["rounds"])

        seeker = self._make_seeker(email="readonly@example.com")
        cand = Candidate.objects.create(
            session=self.session,
            seeker=seeker,
            name=seeker.full_name,
            email=seeker.email,
            pipeline_stage="assessment_submitted",
            status="new",
            current_round_index=1,
        )
        app = JobApplication.objects.create(
            seeker=seeker, session=self.session, candidate=cand, status="applied"
        )
        SavedJob.objects.create(seeker=seeker, session=self.session)
        Notification.objects.create(
            seeker=seeker,
            type="general",
            title="Application Submitted",
            message="Submitted cleanly",
            link=f"/jobs/applications?app_id={app.id}",
        )
        auth = {"HTTP_AUTHORIZATION": self._auth_seeker(seeker)}

        def snapshot():
            return (
                JobApplication.objects.count(),
                list(JobApplication.objects.values_list("status", "accepted_terms")),
                Candidate.objects.count(),
                list(Candidate.objects.values_list("status", "pipeline_stage", "current_round_index")),
                CandidateStageEvent.objects.count(),
                Notification.objects.count(),
                list(Notification.objects.values_list("is_read", "title")),
                SavedJob.objects.count(),
                ApplicantRoundAttempt.objects.count(),
                Session.objects.get(id=self.session.id).status,
            )

        before = snapshot()
        with patch("django.core.mail.send_mail") as mock_send_mail, patch.object(
            seeker_jobs, "send_application_confirmation_to_seeker"
        ) as m_s, patch.object(
            seeker_jobs, "send_application_received_to_company"
        ) as m_c, patch.object(
            seeker_jobs, "send_high_match_alert_to_recruiter"
        ) as m_h:
            self.assertEqual(seeker_jobs.list_jobs(self.factory.get("/api/v1/seeker/jobs", **auth)).status_code, 200)
            self.assertEqual(
                seeker_jobs.job_detail(self.factory.get(f"/api/v1/seeker/jobs/{self.session.id}", **auth), str(self.session.id)).status_code,
                200,
            )
            self.assertEqual(seeker_jobs.my_applications(self.factory.get("/api/v1/seeker/applications", **auth)).status_code, 200)
            self.assertEqual(
                seeker_jobs.application_detail(self.factory.get(f"/api/v1/seeker/applications/{app.id}", **auth), str(app.id)).status_code,
                200,
            )
            self.assertEqual(
                seeker_jobs.application_timeline(self.factory.get(f"/api/v1/seeker/applications/{app.id}/timeline", **auth), str(app.id)).status_code,
                200,
            )
            self.assertEqual(seeker_jobs.get_saved_jobs(self.factory.get("/api/v1/seeker/jobs/saved", **auth)).status_code, 200)
            # Simulate repeated NotificationBell polling
            for _ in range(3):
                self.assertEqual(
                    seeker_jobs.get_notifications(self.factory.get("/api/v1/seeker/notifications", **auth)).status_code,
                    200,
                )

        self.assertEqual(snapshot(), before)
        mock_send_mail.assert_not_called()
        m_s.assert_not_called()
        m_c.assert_not_called()
        m_h.assert_not_called()

    # ── 6. Future announcement deferral & deleted-candidate exclusions ────────

    def test_future_announcement_date_defers_and_deleted_candidates_excluded(self):
        future_dt = (timezone.now() + timedelta(days=5)).isoformat()
        self.session.rounds = [
            {"order": 1, "name": "Screening", "round_type": "mcq", "result_announcement_date": future_dt},
            {"order": 2, "name": "Final Interview", "round_type": "human_interview", "result_announcement_date": future_dt},
        ]
        self.session.save(update_fields=["rounds"])

        seeker = self._make_seeker(email="defer@example.com")
        active_cand = Candidate.objects.create(
            session=self.session,
            seeker=seeker,
            name="Active Cand",
            email=seeker.email,
            status="new",
            current_round_index=1,
        )
        JobApplication.objects.create(
            seeker=seeker, session=self.session, candidate=active_cand, status="applied"
        )
        deleted_cand = Candidate.objects.create(
            session=self.session,
            name="Deleted Cand",
            email="deleted@example.com",
            status="hired",
            current_round_index=2,
            deleted_at=timezone.now(),
        )
        api_hdr = {"HTTP_X_API_KEY": self.api_key.secret_key}

        with patch.object(cand_views, "send_status_update_to_seeker") as m_status, patch.object(
            cand_views, "send_offer_letter_email"
        ) as m_offer:
            resp = cand_views.candidate_action(
                self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{active_cand.id}/action",
                    data=json.dumps({"action": "forward"}),
                    content_type="application/json",
                    **api_hdr,
                ),
                str(self.session.id),
                str(active_cand.id),
            )

        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)["data"]
        self.assertTrue(data["deferred"])
        self.assertEqual(data["code"], "result_announcement_pending")
        active_cand.refresh_from_db()
        self.assertEqual(active_cand.current_round_index, 1)
        self.assertEqual(active_cand.status, "new")
        self.assertEqual(Notification.objects.count(), 0)
        m_status.assert_not_called()
        m_offer.assert_not_called()

        # Deleted candidate excluded from get_candidate, candidate_action, bulk_reject, list_candidates
        self.assertEqual(
            cand_views.get_candidate(
                self.factory.get(f"/api/v1/sessions/{self.session.id}/candidates/{deleted_cand.id}", **api_hdr),
                str(self.session.id),
                str(deleted_cand.id),
            ).status_code,
            404,
        )
        self.assertEqual(
            cand_views.candidate_action(
                self.factory.patch(
                    f"/api/v1/sessions/{self.session.id}/candidates/{deleted_cand.id}/action",
                    data=json.dumps({"action": "reject"}),
                    content_type="application/json",
                    **api_hdr,
                ),
                str(self.session.id),
                str(deleted_cand.id),
            ).status_code,
            404,
        )
        bulk_resp = cand_views.bulk_reject(
            self.factory.delete(
                f"/api/v1/sessions/{self.session.id}/candidates/bulk-reject",
                data=json.dumps({"candidate_ids": [str(deleted_cand.id)]}),
                content_type="application/json",
                **api_hdr,
            ),
            str(self.session.id),
        )
        self.assertEqual(json.loads(bulk_resp.content)["data"]["rejected_count"], 0)

        list_resp = cand_views.list_candidates(
            self.factory.get(f"/api/v1/sessions/{self.session.id}/candidates", **api_hdr),
            str(self.session.id),
        )
        list_data = json.loads(list_resp.content)["data"]
        self.assertEqual(list_data["total"], 1)
        self.assertEqual(list_data["total_hired"], 0)

    # ── 7. Celery release_round_results remains safely disabled ───────────────

    def test_release_round_results_disabled_no_side_effects(self):
        seeker = self._make_seeker(email="celery@example.com")
        cand = Candidate.objects.create(
            session=self.session, seeker=seeker, name="Celery Cand", email=seeker.email, status="new"
        )
        app = JobApplication.objects.create(
            seeker=seeker, session=self.session, candidate=cand, status="applied"
        )
        cw = _import_celery_worker_preserving_socket()
        with patch("django.core.mail.send_mail") as mock_send_mail:
            result = cw.release_round_results(str(app.id), "rejected")

        self.assertEqual(result, {"skipped": True, "reason": "legacy_release_round_results_disabled"})
        app.refresh_from_db()
        cand.refresh_from_db()
        self.assertEqual(app.status, "applied")
        self.assertEqual(cand.status, "new")
        self.assertEqual(Notification.objects.count(), 0)
        mock_send_mail.assert_not_called()
