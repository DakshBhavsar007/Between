"""
Phase 1 Final Privacy Safeguards Tests
──────────────────────────────────────
Covers:
A. Idempotent 30-day retention cleanup (dry-run, purge/anonymize expired records,
   preserve unexpired records and assessment results, reject purged location in
   prerequisite guard, management command output, Celery task delegation).
B. Sensitive location access auditing & non-exposure (ordinary staff denied,
   authorized superuser read logged to AdminAuditLog without raw coords/PII,
   location_summary omits lat/lng, Validate/Location API responses omit coords,
   admin list_display/search_fields exclude coordinates).

Runs strictly against an isolated in-memory SQLite DB with mocked external
agents (zero Neon DB contact, zero real emails, zero R2 calls).
"""

from datetime import timedelta
from io import StringIO
import json
import sys
import unittest
from unittest.mock import MagicMock, patch

from django.contrib import admin as django_admin
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from api.models import (
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    MCQQuestion,
    ProctoringConsent,
    ProctoringRecording,
    Session,
    SessionRound,
)
from api.services.proctoring_prerequisites import evaluate_proctoring_prerequisites
from api.services.proctoring_retention import purge_expired_proctoring_location_data

# Stub agents.interview_agent on import if local env pairs openai==1.30.1 with httpx>=0.28.
# Avoid patch.dict(sys.modules, ...) so transitive PyO3/cryptography imports stay cached.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import proctoring, round_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase1PrivacySafeguardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        AdminAuditLog.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

        self.now = timezone.now()
        self.company = Company.objects.create(
            name="Between",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Intern Drive",
            job_title="Full Stack Developer Intern",
            job_description="JD",
        )
        self.mcq_round = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude",
        )
        self.expired_candidate = Candidate.objects.create(
            session=self.session,
            name="Expired Candidate",
            email="expired@example.com",
        )
        self.active_candidate = Candidate.objects.create(
            session=self.session,
            name="Active Candidate",
            email="active@example.com",
        )
        self.standalone_candidate = Candidate.objects.create(
            session=self.session,
            name="Standalone Consent",
            email="standalone@example.com",
        )

        # Completed attempt with scores & answers — MUST remain intact after retention cleanup.
        self.expired_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.expired_candidate,
            round=self.mcq_round,
            access_token="tok-expired-privacy",
            token_expires_at=self.now + timedelta(days=1),
            status="completed",
            mcq_score=82.5,
            mcq_answers={"q1": "B"},
            overall_score=82.5,
        )
        self.active_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.active_candidate,
            round=self.mcq_round,
            access_token="tok-active-privacy",
            token_hash=__import__("api.services.assessment_invitation_service", fromlist=["hash_invitation_token"]).hash_invitation_token("tok-active-privacy"),
            token_expires_at=self.now + timedelta(days=3),
            status="pending",
        )
        self.standalone_attempt = ApplicantRoundAttempt.objects.create(
            candidate=self.standalone_candidate,
            round=self.mcq_round,
            access_token="tok-standalone-privacy",
            token_expires_at=self.now + timedelta(days=1),
            status="pending",
        )

        # Expired recording + consent (35 days old, expired 5 days ago)
        self.expired_recording = ProctoringRecording.objects.create(
            attempt=self.expired_attempt,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=23.023,
            initial_lng=72.571,
            initial_accuracy_m=42.5,
            latest_lat=23.023,
            latest_lng=72.571,
            latest_accuracy_m=42.5,
            location_drift_m=12.3,
            location_history=[{"lat": 23.023, "lng": 72.571}],
            browser_info={"ua": "Mozilla/5.0"},
            retention_expires_at=self.now - timedelta(days=5),
        )
        self.expired_consent = ProctoringConsent.objects.create(
            candidate=self.expired_candidate,
            attempt=self.expired_attempt,
            policy_version="2026-12-v1",
            location_mode="required_gps",
            location_purpose="Verification purpose",
            policy_snapshot={"policy_version": "2026-12-v1", "retention_days": 30},
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            accommodation_note="Private accommodation note",
            ip_address="203.0.113.10",
            user_agent="TestBrowser/1.0",
        )
        # Backdate accepted_at explicitly (auto_now_add ignores value in create).
        ProctoringConsent.objects.filter(pk=self.expired_consent.pk).update(
            accepted_at=self.now - timedelta(days=35)
        )
        self.expired_consent.refresh_from_db()

        # Standalone expired consent (no recording row)
        self.standalone_consent = ProctoringConsent.objects.create(
            candidate=self.standalone_candidate,
            attempt=self.standalone_attempt,
            policy_version="2026-12-v1",
            location_mode="required_gps",
            location_purpose="Standalone purpose",
            policy_snapshot={"policy_version": "2026-12-v1", "retention_days": 30},
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            accommodation_note="Old note",
            ip_address="198.51.100.77",
            user_agent="OldAgent/2.0",
        )
        ProctoringConsent.objects.filter(pk=self.standalone_consent.pk).update(
            accepted_at=self.now - timedelta(days=31)
        )
        self.standalone_consent.refresh_from_db()

        # Unexpired recording + consent (expires in 25 days)
        self.active_recording = ProctoringRecording.objects.create(
            attempt=self.active_attempt,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=28.614,
            initial_lng=77.209,
            initial_accuracy_m=28.0,
            latest_lat=28.614,
            latest_lng=77.209,
            latest_accuracy_m=28.0,
            location_history=[],
            browser_info={"ua": "Chrome"},
            retention_expires_at=self.now + timedelta(days=25),
        )
        self.active_consent = ProctoringConsent.objects.create(
            candidate=self.active_candidate,
            attempt=self.active_attempt,
            policy_version="2026-12-v1",
            location_mode="required_gps",
            location_purpose="Active purpose",
            policy_snapshot={"policy_version": "2026-12-v1", "retention_days": 30},
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
            accommodation_note="Active note",
            ip_address="192.0.2.5",
            user_agent="ActiveBrowser/1.0",
        )

        # Pre-existing unrelated audit log entry — MUST remain intact.
        self.prior_audit = AdminAuditLog.objects.create(
            admin_email="owner@between.indevs.in",
            admin_role="super_admin",
            action="prior_event",
            target_type="session",
            target_id=str(self.session.id),
            details={"note": "keep me"},
            ip_address="127.0.0.1",
        )

    def tearDown(self):
        AdminAuditLog.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()

    def _post_with_token(self, path, token, payload=None):
        return self.factory.post(
            f"{path}?token={token}",
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def test_dry_run_counts_expired_without_mutating_or_logging(self):
        summary = purge_expired_proctoring_location_data(now=self.now, dry_run=True)
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["recordings_purged"], 1)
        self.assertEqual(summary["consents_anonymized"], 2)

        self.expired_recording.refresh_from_db()
        self.assertEqual(self.expired_recording.initial_lat, 23.023)
        self.assertIsNone(self.expired_recording.deleted_at)
        self.expired_consent.refresh_from_db()
        self.assertEqual(self.expired_consent.ip_address, "203.0.113.10")
        self.assertEqual(AdminAuditLog.objects.filter(action="proctoring_retention_cleanup").count(), 0)

    def test_cleanup_purges_expired_preserves_unexpired_scores_and_is_idempotent(self):
        summary = purge_expired_proctoring_location_data(now=self.now, dry_run=False)
        self.assertFalse(summary["dry_run"])
        self.assertEqual(summary["recordings_purged"], 1)
        self.assertEqual(summary["consents_anonymized"], 2)

        # Expired recording purged
        self.expired_recording.refresh_from_db()
        self.assertIsNone(self.expired_recording.initial_lat)
        self.assertIsNone(self.expired_recording.initial_lng)
        self.assertIsNone(self.expired_recording.initial_accuracy_m)
        self.assertIsNone(self.expired_recording.latest_lat)
        self.assertIsNone(self.expired_recording.latest_lng)
        self.assertIsNone(self.expired_recording.latest_accuracy_m)
        self.assertIsNone(self.expired_recording.location_drift_m)
        self.assertEqual(self.expired_recording.location_history, [])
        self.assertEqual(self.expired_recording.browser_info, {})
        self.assertEqual(self.expired_recording.recording_status, "deleted")
        self.assertEqual(self.expired_recording.deletion_reason, "retention_expired")
        self.assertIsNotNone(self.expired_recording.deleted_at)

        # Expired consents (linked + standalone) anonymized while retaining compliance markers
        for consent in (self.expired_consent, self.standalone_consent):
            consent.refresh_from_db()
            self.assertEqual(consent.ip_address, "")
            self.assertEqual(consent.user_agent, "")
            self.assertEqual(consent.accommodation_note, "")
            self.assertEqual(consent.location_purpose, "")
            self.assertTrue(consent.policy_snapshot.get("retention_anonymized"))
            self.assertEqual(consent.policy_snapshot.get("policy_version"), "2026-12-v1")
            self.assertEqual(consent.policy_snapshot.get("retention_days"), 30)
            self.assertEqual(consent.policy_version, "2026-12-v1")
            self.assertEqual(consent.location_mode, "required_gps")
            self.assertIsNotNone(consent.accepted_at)

        # Unexpired recording & consent completely untouched
        self.active_recording.refresh_from_db()
        self.assertEqual(self.active_recording.initial_lat, 28.614)
        self.assertEqual(self.active_recording.initial_lng, 77.209)
        self.assertEqual(self.active_recording.initial_accuracy_m, 28.0)
        self.assertEqual(self.active_recording.browser_info, {"ua": "Chrome"})
        self.assertIsNone(self.active_recording.deleted_at)

        self.active_consent.refresh_from_db()
        self.assertEqual(self.active_consent.ip_address, "192.0.2.5")
        self.assertEqual(self.active_consent.user_agent, "ActiveBrowser/1.0")
        self.assertEqual(self.active_consent.accommodation_note, "Active note")
        self.assertFalse(self.active_consent.policy_snapshot.get("retention_anonymized", False))

        # Assessment results, candidates, session, and prior audit log preserved
        self.expired_attempt.refresh_from_db()
        self.assertEqual(self.expired_attempt.status, "completed")
        self.assertEqual(self.expired_attempt.mcq_score, 82.5)
        self.assertEqual(self.expired_attempt.mcq_answers, {"q1": "B"})
        self.assertEqual(self.expired_attempt.overall_score, 82.5)
        self.assertTrue(Candidate.objects.filter(pk=self.expired_candidate.pk).exists())
        self.assertTrue(Session.objects.filter(pk=self.session.pk).exists())
        self.assertTrue(AdminAuditLog.objects.filter(pk=self.prior_audit.pk).exists())

        # Audit log written once with counts only (no coordinates or PII)
        cleanup_logs = AdminAuditLog.objects.filter(action="proctoring_retention_cleanup")
        self.assertEqual(cleanup_logs.count(), 1)
        log_details = cleanup_logs.first().details
        self.assertEqual(log_details["recordings_purged"], 1)
        self.assertEqual(log_details["consents_anonymized"], 2)
        self.assertNotIn("23.023", json.dumps(log_details))
        self.assertNotIn("203.0.113.10", json.dumps(log_details))

        # Purged recording is no longer treated as verified location
        prereqs = evaluate_proctoring_prerequisites(self.expired_attempt)
        self.assertFalse(prereqs["location_verified"])
        self.assertIsNone(prereqs["location_summary"])

        # Idempotency check: second run changes nothing and writes no extra audit log
        summary2 = purge_expired_proctoring_location_data(now=self.now, dry_run=False)
        self.assertEqual(summary2["recordings_purged"], 0)
        self.assertEqual(summary2["consents_anonymized"], 0)
        self.assertEqual(AdminAuditLog.objects.filter(action="proctoring_retention_cleanup").count(), 1)

    def test_management_command_dry_run_outputs_json_summary(self):
        out = StringIO()
        call_command("cleanup_expired_proctoring_data", "--dry-run", stdout=out)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["recordings_purged"], 1)
        self.assertEqual(payload["consents_anonymized"], 2)

    def test_celery_task_delegates_to_retention_service(self):
        # Avoid requiring live fitz/Redis in offline test env by temporarily stubbing
        # only fitz, docx, and celery (without reverting unrelated modules such as PyO3/cryptography).
        import importlib

        fake_celery_mod = MagicMock()
        fake_app = MagicMock()
        fake_app.task.return_value = lambda fn: fn
        fake_celery_mod.Celery.return_value = fake_app
        stubs = {"fitz": MagicMock(), "docx": MagicMock(), "celery": fake_celery_mod}
        saved = {k: sys.modules.get(k) for k in stubs}
        saved_cw = sys.modules.get("workers.celery_worker")
        try:
            sys.modules.update(stubs)
            sys.modules.pop("workers.celery_worker", None)
            with patch(
                "api.services.proctoring_retention.purge_expired_proctoring_location_data",
                return_value={"recordings_purged": 0, "consents_anonymized": 0},
            ) as mock_purge:
                cw = importlib.import_module("workers.celery_worker")
                res = cw.cleanup_expired_proctoring_data(dry_run=True)
                mock_purge.assert_called_once_with(
                    dry_run=True,
                    actor_email="celery_retention_task",
                )
                self.assertEqual(res["recordings_purged"], 0)
        finally:
            if saved_cw is None:
                sys.modules.pop("workers.celery_worker", None)
            else:
                sys.modules["workers.celery_worker"] = saved_cw
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_sensitive_location_coordinates_not_exposed_in_assessment_apis(self):
        now_ms = int(self.now.timestamp() * 1000)
        # Validate token response on active attempt with verified coordinates
        val_resp = round_views.validate_test_token(
            self._post_with_token(
                "/api/v1/test/validate-token",
                self.active_attempt.access_token,
                {"token": self.active_attempt.access_token},
            )
        )
        self.assertEqual(val_resp.status_code, 200)
        val_data = json.loads(val_resp.content)["data"]
        self.assertTrue(val_data["location_verified"])
        self.assertIsInstance(val_data["location_summary"], dict)
        self.assertNotIn("lat", val_data["location_summary"])
        self.assertNotIn("lng", val_data["location_summary"])
        self.assertNotIn("initial_lat", val_resp.content.decode("utf-8"))
        self.assertNotIn("28.614", val_resp.content.decode("utf-8"))
        self.assertNotIn("77.209", val_resp.content.decode("utf-8"))

        # Fresh location submit response also omits raw coordinates
        loc_resp = proctoring.submit_proctoring_location(
            self._post_with_token(
                "/api/v1/test/proctoring/location",
                self.active_attempt.access_token,
                {
                    "latitude": 28.614,
                    "longitude": 77.209,
                    "accuracy": 25.0,
                    "captured_at": now_ms,
                },
            )
        )
        self.assertEqual(loc_resp.status_code, 200)
        loc_data = json.loads(loc_resp.content)["data"]
        self.assertNotIn("lat", loc_data["location_summary"])
        self.assertNotIn("lng", loc_data["location_summary"])
        self.assertNotIn("28.614", loc_resp.content.decode("utf-8"))
        self.assertNotIn("77.209", loc_resp.content.decode("utf-8"))

    def test_admin_access_restrictions_and_sensitive_read_audit_logging(self):
        rec_admin = django_admin.site._registry[ProctoringRecording]
        consent_admin = django_admin.site._registry[ProctoringConsent]

        # Ordinary staff denied all permissions and NO audit log emitted on denied view
        staff_user = MagicMock(is_active=True, is_staff=True, is_superuser=False, email="staff@between.indevs.in")
        staff_req = self.factory.get(f"/admin/api/proctoringrecording/{self.active_recording.id}/change/")
        staff_req.user = staff_user

        for model_admin in (rec_admin, consent_admin):
            self.assertFalse(model_admin.has_module_permission(staff_req))
            self.assertFalse(model_admin.has_view_permission(staff_req))
            self.assertFalse(model_admin.has_add_permission(staff_req))
            self.assertFalse(model_admin.has_change_permission(staff_req))

        with patch.object(django_admin.ModelAdmin, "change_view", side_effect=PermissionDenied):
            with self.assertRaises(PermissionDenied):
                rec_admin.change_view(staff_req, str(self.active_recording.id))
            with self.assertRaises(PermissionDenied):
                consent_admin.change_view(staff_req, str(self.active_consent.id))

        self.assertEqual(
            AdminAuditLog.objects.filter(
                action__in=("view_proctoring_recording_location", "view_proctoring_consent")
            ).count(),
            0,
        )

        # Authorized superuser viewing recording and consent IS logged without coords/PII
        super_user = MagicMock(is_active=True, is_staff=True, is_superuser=True, email="root@between.indevs.in")
        rec_req = self.factory.get(
            f"/admin/api/proctoringrecording/{self.active_recording.id}/change/",
            REMOTE_ADDR="10.0.0.5",
        )
        rec_req.user = super_user

        consent_req = self.factory.get(
            f"/admin/api/proctoringconsent/{self.active_consent.id}/change/",
            REMOTE_ADDR="10.0.0.5",
        )
        consent_req.user = super_user

        with patch.object(django_admin.ModelAdmin, "change_view", return_value=HttpResponse("ok")):
            rec_admin.change_view(rec_req, str(self.active_recording.id))
            consent_admin.change_view(consent_req, str(self.active_consent.id))

        rec_log = AdminAuditLog.objects.get(action="view_proctoring_recording_location")
        self.assertEqual(rec_log.admin_email, "root@between.indevs.in")
        self.assertEqual(rec_log.admin_role, "super_admin")
        self.assertEqual(rec_log.target_type, "proctoring_recording")
        self.assertEqual(rec_log.target_id, str(self.active_recording.id))
        self.assertTrue(rec_log.details["has_coordinates"])
        self.assertEqual(rec_log.details["location_mode"], "required_gps")
        self.assertNotIn("28.614", json.dumps(rec_log.details))
        self.assertNotIn("77.209", json.dumps(rec_log.details))

        consent_log = AdminAuditLog.objects.get(action="view_proctoring_consent")
        self.assertEqual(consent_log.admin_email, "root@between.indevs.in")
        self.assertEqual(consent_log.target_type, "proctoring_consent")
        self.assertEqual(consent_log.target_id, str(self.active_consent.id))
        self.assertNotIn("192.0.2.5", json.dumps(consent_log.details))
        self.assertNotIn("Active note", json.dumps(consent_log.details))

        # Non-existent object ID produces no spurious audit log
        with patch.object(django_admin.ModelAdmin, "change_view", return_value=HttpResponse("ok")):
            rec_admin.change_view(rec_req, "00000000-0000-0000-0000-000000000000")
        self.assertEqual(AdminAuditLog.objects.filter(action="view_proctoring_recording_location").count(), 1)
