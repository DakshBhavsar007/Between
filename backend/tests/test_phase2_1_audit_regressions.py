"""
Phase 2.1 — Candidate Pipeline Security & Data-Integrity Audit Regressions
───────────────────────────────────────────────────────────────────────────
Focused tests covering every defect confirmed in the Phase 2.1 audit.
Runs strictly against isolated in-memory SQLite (zero Neon DB contact, zero emails).
"""

from datetime import timedelta
import json
import unittest
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError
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
    CandidateStageEvent,
    Company,
    DataDeletionRequest,
    JobApplication,
    JobSeekerAccount,
    ProctoringConsent,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
)
from api.views import admin_mail_studio, admin_pipeline


def _make_admin_jwt(email: str, role: str) -> str:
    return jwt.encode(
        {
            "company_id": "admin",
            "email": email,
            "role": role,
            "is_admin": True,
            "exp": timezone.now() + timedelta(minutes=30),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


class Phase21AuditRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.super_token = _make_admin_jwt("root@between.indevs.in", "super_admin")
        self.hm_token = _make_admin_jwt("hm@between.indevs.in", "hiring_manager")
        self.reviewer_token = _make_admin_jwt("rev@between.indevs.in", "reviewer")

        self.hm_user = AdminUser.objects.create(
            email="hm@between.indevs.in", full_name="HM", password_hash="x", role="hiring_manager", is_active=True
        )
        self.inactive_user = AdminUser.objects.create(
            email="inactive@between.indevs.in", full_name="Inactive", password_hash="x", role="hiring_manager", is_active=False
        )
        self.support_user = AdminUser.objects.create(
            email="support@between.indevs.in", full_name="Support", password_hash="x", role="support_admin", is_active=True
        )
        self.company = Company.objects.create(name="Between", email="hiring@between.indevs.in", password_hash="x")
        self.session_a = Session.objects.create(
            company=self.company, name="Drive A", job_title="Intern A", job_description="JD"
        )
        self.session_b = Session.objects.create(
            company=self.company, name="Drive B", job_title="Intern B", job_description="JD"
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session_a, round_type="mcq", round_number=1, name="Aptitude"
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Test Seeker", email="seeker@example.com", password_hash="x"
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        AdminAuditLog.objects.all().delete()
        RecruitmentEmailLog.objects.all().delete()
        DataDeletionRequest.objects.all().delete()
        ProctoringConsent.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        CandidateNote.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        Company.objects.all().delete()
        AdminUser.objects.all().delete()

    def _req(self, method, path, token, payload=None, raw_body=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if method == "GET":
            return self.factory.get(path, **headers)
        fn = getattr(self.factory, method.lower())
        data = raw_body if raw_body is not None else json.dumps(payload or {})
        return fn(path, data=data, content_type="application/json", **headers)

    def _create(self, session=None, token=None, **overrides):
        body = {
            "session_id": str((session or self.session_a).id),
            "name": "Priya Sharma",
            "email": "priya@example.com",
            "phone": "9876543210",
            **overrides,
        }
        return admin_pipeline.pipeline_candidates_root(
            self._req("POST", "/api/v1/admin/recruitment/pipeline/candidates", token or self.hm_token, body)
        )

    def test_bulk_stage_event_mutation_and_delete_blocked(self):
        cand = json.loads(self._create().content)["data"]["candidate"]
        evt = CandidateStageEvent.objects.get(candidate_id=cand["id"])

        with self.assertRaises(ValidationError):
            CandidateStageEvent.objects.filter(id=evt.id).update(reason="tampered")
        with self.assertRaises(ValidationError):
            CandidateStageEvent.objects.filter(id=evt.id).delete()
        with self.assertRaises(ValidationError):
            evt.reason = "tampered"
            CandidateStageEvent.objects.bulk_update([evt], ["reason"])

    def test_merge_preserves_all_fks_rejects_retry_and_missing_session(self):
        c_target = json.loads(self._create(email="target@example.com", phone="").content)["data"]["candidate"]
        c_source = json.loads(
            self._create(
                email="source@example.com",
                phone="9876543210",
                accommodations={"waive_location": True},
            ).content
        )["data"]["candidate"]

        att = ApplicantRoundAttempt.objects.create(
            candidate_id=c_source["id"],
            round=self.round_mcq,
            access_token="tok-src-merge",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="completed",
            mcq_score=77.0,
        )
        rec = ProctoringRecording.objects.create(
            attempt=att,
            storage_backend="none",
            location_mode="required_gps",
            retention_expires_at=timezone.now() + timedelta(days=30),
        )
        consent = ProctoringConsent.objects.create(
            candidate_id=c_source["id"],
            attempt=att,
            consent_camera=True,
            consent_microphone=True,
            consent_location=True,
        )
        dsar = DataDeletionRequest.objects.create(
            candidate_id=c_source["id"],
            normalized_email="source@example.com",
            request_type="export_data",
        )
        app = JobApplication.objects.create(
            seeker=self.seeker, session=self.session_a, candidate_id=c_source["id"], status="applied"
        )
        RecruitmentEmailLog.objects.create(
            candidate_id=c_source["id"], recipient_email="source@example.com", subject="Hi", status="sent"
        )
        CandidateNote.objects.create(
            candidate_id=c_source["id"], body="src note", author_email="rev@between.indevs.in", author_role="reviewer"
        )

        # Missing session_id rejected
        missing_sess = admin_pipeline.pipeline_merge_candidates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/merge",
                self.hm_token,
                {"source_candidate_id": c_source["id"], "target_candidate_id": c_target["id"], "reason": "Confirmed duplicate"},
            )
        )
        self.assertEqual(missing_sess.status_code, 400)
        self.assertEqual(json.loads(missing_sess.content)["data"]["code"], "missing_session_id")

        # Valid merge preserves all FKs and flags source accommodations without silently transferring waiver
        ok = admin_pipeline.pipeline_merge_candidates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/merge",
                self.hm_token,
                {
                    "source_candidate_id": c_source["id"],
                    "target_candidate_id": c_target["id"],
                    "session_id": str(self.session_a.id),
                    "reason": "Verified duplicate applicant",
                },
            )
        )
        self.assertEqual(ok.status_code, 200)
        summary = json.loads(ok.content)["data"]["merge_summary"]
        self.assertEqual(summary["moved_attempts"], 1)
        self.assertEqual(summary["moved_consents"], 1)
        self.assertEqual(summary["moved_deletion_requests"], 1)
        self.assertEqual(summary["moved_applications"], 1)
        self.assertEqual(summary["moved_email_logs"], 1)
        self.assertEqual(summary["moved_notes"], 1)
        self.assertEqual(summary["moved_stage_events"], 1)
        self.assertTrue(summary["source_had_accommodations"])

        consent.refresh_from_db()
        dsar.refresh_from_db()
        rec.refresh_from_db()
        target_obj = Candidate.objects.get(id=c_target["id"])
        self.assertEqual(str(consent.candidate_id), c_target["id"])
        self.assertEqual(str(dsar.candidate_id), c_target["id"])
        self.assertEqual(str(rec.attempt.candidate_id), c_target["id"])
        self.assertFalse(target_obj.accommodations.get("waive_location", False))

        # Repeated merge returns 409 already_merged
        retry = admin_pipeline.pipeline_merge_candidates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/merge",
                self.hm_token,
                {
                    "source_candidate_id": c_source["id"],
                    "target_candidate_id": c_target["id"],
                    "session_id": str(self.session_a.id),
                    "reason": "Retry duplicate merge",
                },
            )
        )
        self.assertEqual(retry.status_code, 409)
        self.assertEqual(json.loads(retry.content)["data"]["code"], "already_merged")

    def test_recruiter_assignment_authorization_and_meta_filtering(self):
        meta = json.loads(
            admin_pipeline.pipeline_meta(self._req("GET", "/api/v1/admin/recruitment/pipeline/meta", self.hm_token)).content
        )["data"]
        emails = [r["email"] for r in meta["assignable_recruiters"]]
        self.assertIn("hm@between.indevs.in", emails)
        self.assertNotIn("inactive@between.indevs.in", emails)
        self.assertNotIn("support@between.indevs.in", emails)

        cand = json.loads(self._create(assigned_recruiter_id=str(self.hm_user.id)).content)["data"]["candidate"]
        cid = cand["id"]

        bad_cases = [
            ({"assigned_recruiter_id": str(self.inactive_user.id)}, "recruiter_inactive"),
            ({"assigned_recruiter_email": "inactive@between.indevs.in"}, "recruiter_inactive"),
            ({"assigned_recruiter_id": str(self.support_user.id)}, "recruiter_role_not_eligible"),
            ({"assigned_recruiter_email": "support@between.indevs.in"}, "recruiter_role_not_eligible"),
            ({"assigned_recruiter_email": "attacker@evil.example"}, "recruiter_not_found"),
            ({"assigned_recruiter_id": "not-a-uuid"}, "invalid_uuid"),
        ]
        for payload, code in bad_cases:
            r = admin_pipeline.pipeline_candidate_assign(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/assign", self.hm_token, payload),
                cid,
            )
            self.assertEqual(r.status_code, 400, f"Expected 400 for {payload}, got {r.status_code}")
            self.assertEqual(json.loads(r.content)["data"]["code"], code)

        # Unrelated PATCH preserves existing assignment
        upd = admin_pipeline.pipeline_candidate_detail(
            self._req("PATCH", f"/api/v1/admin/recruitment/pipeline/candidates/{cid}", self.hm_token, {"location": "Pune"}),
            cid,
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(json.loads(upd.content)["data"]["candidate"]["assigned_recruiter_email"], "hm@between.indevs.in")

        # Assigning inactive user on POST /candidates also rejected
        bad_create = self._create(email="x@example.com", assigned_recruiter_email="inactive@between.indevs.in")
        self.assertEqual(bad_create.status_code, 400)
        self.assertEqual(json.loads(bad_create.content)["data"]["code"], "recruiter_inactive")

    def test_accommodations_waiver_metadata_cannot_be_spoofed(self):
        c = json.loads(
            self._create(
                accommodations={
                    "waive_location": True,
                    "waive_location_authorized_by": "spoofed@evil.com",
                    "waive_location_authorized_role": "super_admin",
                }
            ).content
        )["data"]["candidate"]
        self.assertEqual(c["accommodations"]["waive_location_authorized_by"], "hm@between.indevs.in")
        self.assertEqual(c["accommodations"]["waive_location_authorized_role"], "hiring_manager")

        # PATCH attempting to overwrite authorized_by / authorized_role is ignored
        upd = admin_pipeline.pipeline_candidate_detail(
            self._req(
                "PATCH",
                f"/api/v1/admin/recruitment/pipeline/candidates/{c['id']}",
                self.hm_token,
                {
                    "accommodations": {
                        "waive_location_authorized_by": "fake@admin.com",
                        "waive_location_authorized_role": "super_admin",
                    }
                },
            ),
            c["id"],
        )
        acc = json.loads(upd.content)["data"]["candidate"]["accommodations"]
        self.assertEqual(acc["waive_location_authorized_by"], "hm@between.indevs.in")
        self.assertEqual(acc["waive_location_authorized_role"], "hiring_manager")

        # Disabling waive_location clears authorization metadata
        clr = admin_pipeline.pipeline_candidate_detail(
            self._req(
                "PATCH",
                f"/api/v1/admin/recruitment/pipeline/candidates/{c['id']}",
                self.hm_token,
                {"accommodations": {"waive_location": False}},
            ),
            c["id"],
        )
        acc2 = json.loads(clr.content)["data"]["candidate"]["accommodations"]
        self.assertNotIn("waive_location_authorized_by", acc2)
        self.assertNotIn("waive_location_authorized_role", acc2)

    def test_integrity_error_handled_safely_on_create(self):
        with patch("api.services.candidate_pipeline_service.Candidate.objects.create", side_effect=IntegrityError("dup")):
            resp = self._create(email="race@example.com")
            self.assertEqual(resp.status_code, 409)
            self.assertEqual(json.loads(resp.content)["data"]["code"], "duplicate_conflict")

    def test_uuid_stage_json_length_idor_and_denied_audit_edge_cases(self):
        # Malformed UUIDs return 400 (never 500)
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates?session_id=bad-uuid", self.hm_token)
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_detail(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates/bad-uuid", self.hm_token),
                "bad-uuid",
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_history(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates/bad-uuid/history", self.hm_token),
                "bad-uuid",
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_notes(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates/bad-uuid/notes", self.hm_token),
                "bad-uuid",
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_mail_studio.recruitment_mail_history(
                self._req("GET", "/api/v1/admin/recruitment/mail/history?candidate_id=bad-uuid", self.hm_token)
            ).status_code,
            400,
        )

        # Invalid stage filter returns 400 instead of silently ignoring
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates?stage=bogus", self.hm_token)
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates?stages=applied,bogus", self.hm_token)
            ).status_code,
            400,
        )

        # Malformed JSON & non-object JSON return 400
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("POST", "/api/v1/admin/recruitment/pipeline/candidates", self.hm_token, raw_body="{bad json")
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("POST", "/api/v1/admin/recruitment/pipeline/candidates", self.hm_token, raw_body="[1,2,3]")
            ).status_code,
            400,
        )

        # Excessively long name/reason/notes return 400
        self.assertEqual(self._create(name="A" * 256).status_code, 400)
        cand_b = json.loads(self._create(session=self.session_b, email="b@example.com").content)["data"]["candidate"]
        cb_id = cand_b["id"]
        self.assertEqual(
            admin_pipeline.pipeline_candidate_transition(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/transition",
                    self.hm_token,
                    {"to_stage": "aptitude", "reason": "R" * 1001},
                ),
                cb_id,
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_notes(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/notes",
                    self.hm_token,
                    {"body": "N" * 5001},
                ),
                cb_id,
            ).status_code,
            400,
        )

        # Cross-session IDOR rejected with 404 across ALL single-candidate endpoints
        sa = str(self.session_a.id)
        self.assertEqual(
            admin_pipeline.pipeline_candidate_detail(
                self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}?session_id={sa}", self.hm_token),
                cb_id,
            ).status_code,
            404,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_detail(
                self._req("PATCH", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}", self.hm_token, {"session_id": sa, "location": "X"}),
                cb_id,
            ).status_code,
            404,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_transition(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/transition", self.hm_token, {"session_id": sa, "to_stage": "aptitude"}),
                cb_id,
            ).status_code,
            404,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_history(
                self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/history?session_id={sa}", self.hm_token),
                cb_id,
            ).status_code,
            404,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_assign(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/assign", self.hm_token, {"session_id": sa, "assigned_recruiter_email": "hm@between.indevs.in"}),
                cb_id,
            ).status_code,
            404,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_notes(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/notes", self.hm_token, {"session_id": sa, "body": "x"}),
                cb_id,
            ).status_code,
            404,
        )

        # Denied sensitive mutations emit AdminAuditLog entries
        self.assertEqual(self._create(token=self.reviewer_token, email="deny@example.com").status_code, 403)
        self.assertEqual(
            admin_pipeline.pipeline_candidate_detail(
                self._req("PATCH", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}", self.reviewer_token, {"location": "X"}),
                cb_id,
            ).status_code,
            403,
        )
        self.assertTrue(AdminAuditLog.objects.filter(action="pipeline_create_denied").exists())
        self.assertTrue(AdminAuditLog.objects.filter(action="pipeline_update_denied").exists())

        # Denied hired override by hiring_manager also writes audit log
        admin_pipeline.pipeline_candidate_transition(
            self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/transition", self.hm_token, {"to_stage": "hired", "manual_override": True, "reason": "Direct hire test"}),
            cb_id,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_transition(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cb_id}/transition", self.hm_token, {"to_stage": "on_hold", "manual_override": True, "reason": "Attempt exit hired"}),
                cb_id,
            ).status_code,
            403,
        )
        self.assertTrue(AdminAuditLog.objects.filter(action="candidate_stage_override_denied").exists())
