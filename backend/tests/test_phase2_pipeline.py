"""
Phase 2 — Unified Candidate Management & 7-Stage Pipeline Tests
───────────────────────────────────────────────────────────────
Covers:
- Candidate CRUD permissions (super_admin, hiring_manager, reviewer, support_admin)
- External and registered Job Seeker candidate creation
- Email normalization (trim + lowercase) and phone normalization
- Duplicate detection (same-session email blocked, cross-session informational,
  phone soft-match warning, never name-only matching, explicit authorized merge)
- Cross-session isolation (IDOR protection)
- Complete 7-stage lifecycle (applied -> aptitude -> coding -> ai_interview ->
  human_interview -> final_selection -> offer -> hired) + outcomes (rejected,
  withdrawn, on_hold)
- Invalid transition rejection, manual override with role + mandatory reason,
  no automatic AI advancement
- Immutable CandidateStageEvent (update & delete blocked at model & admin level)
- Recruiter assignment permissions & AdminAuditLog entries
- Internal notes access (admin-only, append-only)
- Pagination, search (name/email/phone), session/stage/date filters & stage_counts
- Concurrency safety: expected_version conflict (409) & idempotency_key replay
- Zero proctoring coordinates or raw tokens leaked in candidate detail API

Runs strictly against isolated in-memory SQLite (zero Neon DB contact, zero emails).
"""

from datetime import timedelta
import json
import os
import unittest
from unittest.mock import MagicMock

from django.contrib import admin as django_admin
from django.core.exceptions import ValidationError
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
    JobApplication,
    JobSeekerAccount,
    ProctoringRecording,
    RecruitmentEmailLog,
    Session,
    SessionRound,
)
from api.services.candidate_pipeline_service import (
    normalize_email,
    normalize_phone,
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


class Phase2PipelineTests(unittest.TestCase):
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
        self.support_token = _make_admin_jwt("sup@between.indevs.in", "support_admin")

        self.hm_user = AdminUser.objects.create(
            email="hm@between.indevs.in",
            full_name="Hiring Manager",
            password_hash="hashed",
            role="hiring_manager",
            is_active=True,
        )
        self.company = Company.objects.create(
            name="Between",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session_a = Session.objects.create(
            company=self.company,
            name="Winter Intern Drive",
            job_title="Full Stack Developer Intern",
            job_description="Build AI recruitment tools",
            work_location="Remote",
            stipend_display="₹10,000/month",
            is_internal_recruitment=True,
        )
        self.session_b = Session.objects.create(
            company=self.company,
            name="Backend Drive",
            job_title="Backend Engineer",
            job_description="Django APIs",
            work_location="Bengaluru",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session_a, round_type="mcq", round_number=1, name="Aptitude"
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session_a, round_type="coding", round_number=2, name="Coding"
        )
        self.round_ai = SessionRound.objects.create(
            session=self.session_a, round_type="interview", round_number=3, name="AI Interview"
        )
        self.round_human = SessionRound.objects.create(
            session=self.session_a, round_type="human_interview", round_number=4, name="Human Panel"
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Priya Sharma",
            email="priya@example.com",
            password_hash="hash",
            phone="+91 98765 43210",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        AdminAuditLog.objects.all().delete()
        RecruitmentEmailLog.objects.all().delete()
        ProctoringRecording.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        CandidateNote.objects.all().delete()
        JobApplication.objects.all().delete()
        # Deleting Candidate cascades to CandidateStageEvent at SQL level without invoking bulk delete on immutable manager.
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        Company.objects.all().delete()
        AdminUser.objects.all().delete()

    def _req(self, method, path, token, payload=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if method == "GET":
            return self.factory.get(path, **headers)
        fn = getattr(self.factory, method.lower())
        return fn(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            **headers,
        )

    def _create_candidate(self, token=None, **overrides):
        body = {
            "session_id": str(self.session_a.id),
            "name": "Priya Sharma",
            "email": "  PRIYA@Example.COM  ",
            "phone": "+91 98765-43210",
            "location": "Remote",
            **overrides,
        }
        return admin_pipeline.pipeline_candidates_root(
            self._req("POST", "/api/v1/admin/recruitment/pipeline/candidates", token or self.hm_token, body)
        )

    def test_normalization_helpers(self):
        self.assertEqual(normalize_email("  Alice.Doe@Example.COM \n"), "alice.doe@example.com")
        self.assertEqual(normalize_phone("+91 (98765) 432-10"), "919876543210")

    def test_rbac_enforcement_across_pipeline_endpoints(self):
        # Support admin denied everywhere
        self.assertEqual(
            admin_pipeline.pipeline_meta(self._req("GET", "/api/v1/admin/recruitment/pipeline/meta", self.support_token)).status_code,
            403,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates", self.support_token)
            ).status_code,
            403,
        )

        # Hiring manager can create
        resp = self._create_candidate(token=self.hm_token)
        self.assertEqual(resp.status_code, 201)
        cand_id = json.loads(resp.content)["data"]["candidate"]["id"]

        # Reviewer can read & add internal notes, CANNOT create, update, transition, assign, or merge
        self.assertEqual(
            admin_pipeline.pipeline_candidates_root(
                self._req("GET", "/api/v1/admin/recruitment/pipeline/candidates", self.reviewer_token)
            ).status_code,
            200,
        )
        self.assertEqual(
            self._create_candidate(token=self.reviewer_token, email="new@example.com").status_code,
            403,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_detail(
                self._req("PATCH", f"/api/v1/admin/recruitment/pipeline/candidates/{cand_id}", self.reviewer_token, {"location": "Pune"}),
                cand_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_transition(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cand_id}/transition", self.reviewer_token, {"to_stage": "aptitude"}),
                cand_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            admin_pipeline.pipeline_candidate_assign(
                self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{cand_id}/assign", self.reviewer_token, {"assigned_recruiter_email": "hm@between.indevs.in"}),
                cand_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            admin_pipeline.pipeline_merge_candidates(
                self._req("POST", "/api/v1/admin/recruitment/pipeline/candidates/merge", self.reviewer_token, {}),
            ).status_code,
            403,
        )
        # Reviewer CAN append an internal note
        note_resp = admin_pipeline.pipeline_candidate_notes(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cand_id}/notes",
                self.reviewer_token,
                {"body": "Strong coding fundamentals.", "note_type": "human_interview"},
            ),
            cand_id,
        )
        self.assertEqual(note_resp.status_code, 201)

    def test_duplicate_detection_normalization_and_name_not_matched(self):
        # Create Priya (links to JobSeekerAccount automatically by email)
        r1 = self._create_candidate()
        self.assertEqual(r1.status_code, 201)
        c1 = json.loads(r1.content)["data"]["candidate"]
        self.assertEqual(c1["normalized_email"], "priya@example.com")
        self.assertEqual(c1["normalized_phone"], "919876543210")
        self.assertTrue(c1["is_registered_seeker"])

        # Same email (different case/whitespace) in SAME session -> 409 blocked
        r_dup = self._create_candidate(name="Different Name", email="priya@example.com ")
        self.assertEqual(r_dup.status_code, 409)
        self.assertEqual(json.loads(r_dup.content)["data"]["code"], "duplicate_candidate_email")

        # Same name ONLY (different email & phone) -> allowed, NOT flagged as duplicate!
        r_name = self._create_candidate(name="Priya Sharma", email="priya.other@example.com", phone="+91 70000 11111")
        self.assertEqual(r_name.status_code, 201)
        warnings_name = json.loads(r_name.content)["data"]["warnings"]
        self.assertEqual(warnings_name["phone_soft_matches"], [])

        # Different email + matching phone (last 10 digits) -> ALLOWED with soft-match warning only!
        r_phone = self._create_candidate(name="P. Sharma", email="p.sharma@example.com", phone="9876543210")
        self.assertEqual(r_phone.status_code, 201)
        warnings_phone = json.loads(r_phone.content)["data"]["warnings"]
        self.assertEqual(len(warnings_phone["phone_soft_matches"]), 1)
        self.assertEqual(warnings_phone["phone_soft_matches"][0]["id"], c1["id"])

        # Same email in DIFFERENT session -> ALLOWED with informational cross-session note
        r_cross = self._create_candidate(session_id=str(self.session_b.id), email="priya@example.com", phone="9999988888")
        self.assertEqual(r_cross.status_code, 201)
        warnings_cross = json.loads(r_cross.content)["data"]["warnings"]
        self.assertEqual(len(warnings_cross["cross_session_email_matches"]), 1)

        # Standalone duplicate check endpoint
        chk = admin_pipeline.pipeline_check_duplicates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/check-duplicates",
                self.reviewer_token,
                {"session_id": str(self.session_a.id), "email": "PRIYA@example.com", "phone": "9876543210"},
            )
        )
        chk_data = json.loads(chk.content)["data"]
        self.assertTrue(chk_data["has_same_session_email_duplicate"])

    def test_explicit_authorized_merge_preserves_history(self):
        c_primary = json.loads(self._create_candidate(email="primary@example.com", phone="").content)["data"]["candidate"]
        c_secondary = json.loads(
            self._create_candidate(name="Secondary", email="secondary@example.com", phone="9876543210").content
        )["data"]["candidate"]

        # Attach attempt, note, email log, and application to secondary
        att = ApplicantRoundAttempt.objects.create(
            candidate_id=c_secondary["id"],
            round=self.round_mcq,
            access_token="tok-merge-1",
            token_prefix="tok-merg",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="completed",
            mcq_score=88.0,
        )
        CandidateNote.objects.create(
            candidate_id=c_secondary["id"],
            body="Note from secondary",
            author_email="rev@between.indevs.in",
            author_role="reviewer",
        )
        RecruitmentEmailLog.objects.create(
            candidate_id=c_secondary["id"],
            recipient_email="secondary@example.com",
            subject="Aptitude Invite",
            status="sent",
        )
        app = JobApplication.objects.create(
            seeker=self.seeker,
            session=self.session_a,
            candidate_id=c_secondary["id"],
            status="applied",
        )

        # Cross-session merge rejected
        c_other_sess = json.loads(
            self._create_candidate(session_id=str(self.session_b.id), email="other@example.com").content
        )["data"]["candidate"]
        bad_merge = admin_pipeline.pipeline_merge_candidates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/merge",
                self.hm_token,
                {
                    "source_candidate_id": c_other_sess["id"],
                    "target_candidate_id": c_primary["id"],
                    "session_id": str(self.session_a.id),
                    "reason": "Testing invalid cross-session merge",
                },
            )
        )
        self.assertEqual(bad_merge.status_code, 400)

        # Authorized same-session merge succeeds & preserves all history
        ok_merge = admin_pipeline.pipeline_merge_candidates(
            self._req(
                "POST",
                "/api/v1/admin/recruitment/pipeline/candidates/merge",
                self.hm_token,
                {
                    "source_candidate_id": c_secondary["id"],
                    "target_candidate_id": c_primary["id"],
                    "session_id": str(self.session_a.id),
                    "reason": "Confirmed same applicant via phone and interview",
                },
            )
        )
        self.assertEqual(ok_merge.status_code, 200)
        summary = json.loads(ok_merge.content)["data"]["merge_summary"]
        self.assertEqual(summary["moved_attempts"], 1)
        self.assertEqual(summary["moved_notes"], 1)
        self.assertEqual(summary["moved_email_logs"], 1)
        self.assertEqual(summary["moved_applications"], 1)

        att.refresh_from_db()
        app.refresh_from_db()
        self.assertEqual(str(att.candidate_id), c_primary["id"])
        self.assertEqual(str(app.candidate_id), c_primary["id"])
        self.assertIsNotNone(Candidate.objects.get(id=c_secondary["id"]).deleted_at)
        self.assertEqual(Candidate.objects.get(id=c_primary["id"]).phone, "9876543210")
        self.assertTrue(AdminAuditLog.objects.filter(action="merge_candidates", target_id=c_primary["id"]).exists())

    def test_complete_7_stage_lifecycle_override_immutability_and_concurrency(self):
        created = json.loads(self._create_candidate(initial_note="Applied via portal").content)["data"]["candidate"]
        cid = created["id"]
        ver = created["version"]

        # Create high AI/MCQ scores — verify stage does NOT auto-advance!
        att_mcq = ApplicantRoundAttempt.objects.create(
            candidate_id=cid,
            round=self.round_mcq,
            access_token="secret-raw-token-never-expose",
            token_hash="secret-hash-never-expose",
            token_prefix="sec-pref",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="completed",
            mcq_score=98.0,
            overall_score=98.0,
        )
        # Attach sensitive GPS recording — MUST NOT leak in pipeline detail!
        ProctoringRecording.objects.create(
            attempt=att_mcq,
            storage_backend="none",
            location_mode="required_gps",
            initial_lat=23.023,
            initial_lng=72.571,
            initial_accuracy_m=30.0,
            retention_expires_at=timezone.now() + timedelta(days=30),
        )
        self.assertEqual(Candidate.objects.get(id=cid).pipeline_stage, "applied")

        # Direct PATCH to pipeline_stage rejected
        patch_bad = admin_pipeline.pipeline_candidate_detail(
            self._req("PATCH", f"/api/v1/admin/recruitment/pipeline/candidates/{cid}", self.hm_token, {"pipeline_stage": "offer"}),
            cid,
        )
        self.assertEqual(patch_bad.status_code, 400)
        self.assertEqual(json.loads(patch_bad.content)["data"]["code"], "use_transition_endpoint")

        # Invalid skip without manual_override rejected
        skip_bad = admin_pipeline.pipeline_candidate_transition(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                self.hm_token,
                {"to_stage": "offer", "expected_version": ver},
            ),
            cid,
        )
        self.assertEqual(skip_bad.status_code, 400)
        self.assertEqual(json.loads(skip_bad.content)["data"]["code"], "invalid_transition")

        # Full 7-stage lifecycle -> hired
        steps = [
            ("aptitude", "Shortlisted for aptitude round", "idem-step-1"),
            ("coding", "Passed aptitude review by human admin", "idem-step-2"),
            ("ai_interview", "Cleared coding problem review", "idem-step-3"),
            ("human_interview", "Reviewed AI interview transcript", "idem-step-4"),
            ("final_selection", "Strong panel feedback", "idem-step-5"),
            ("offer", "Approved ₹10,000/month remote internship offer", "idem-step-6"),
            ("hired", "Offer accepted by candidate", "idem-step-7"),
        ]
        for next_stage, reason, idem_key in steps:
            r = admin_pipeline.pipeline_candidate_transition(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                    self.hm_token,
                    {
                        "to_stage": next_stage,
                        "reason": reason,
                        "notes": f"Notes for {next_stage}",
                        "expected_version": ver,
                        "idempotency_key": idem_key,
                    },
                ),
                cid,
            )
            self.assertEqual(r.status_code, 200, f"Failed moving to {next_stage}: {r.content}")
            payload = json.loads(r.content)["data"]
            self.assertFalse(payload["idempotent_replay"])
            ver = payload["candidate"]["version"]

        # Idempotent retry of last step does NOT duplicate CandidateStageEvent or bump version!
        evt_count_before = CandidateStageEvent.objects.filter(candidate_id=cid).count()
        replay_resp = admin_pipeline.pipeline_candidate_transition(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                self.hm_token,
                {"to_stage": "hired", "reason": "retry", "idempotency_key": "idem-step-7"},
            ),
            cid,
        )
        self.assertEqual(replay_resp.status_code, 200)
        self.assertTrue(json.loads(replay_resp.content)["data"]["idempotent_replay"])
        self.assertEqual(CandidateStageEvent.objects.filter(candidate_id=cid).count(), evt_count_before)
        self.assertEqual(Candidate.objects.get(id=cid).version, ver)

        # Stale expected_version -> 409 version_conflict
        stale_resp = admin_pipeline.pipeline_candidate_transition(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                self.super_token,
                {"to_stage": "on_hold", "reason": "stale tab attempt", "manual_override": True, "expected_version": 1},
            ),
            cid,
        )
        self.assertEqual(stale_resp.status_code, 409)
        self.assertEqual(json.loads(stale_resp.content)["data"]["code"], "version_conflict")

        # Leaving 'hired' blocked for hiring_manager, allowed for super_admin with mandatory reason
        hm_out = admin_pipeline.pipeline_candidate_transition(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                self.hm_token,
                {"to_stage": "on_hold", "reason": "Administrative correction", "manual_override": True},
            ),
            cid,
        )
        self.assertEqual(hm_out.status_code, 403)

        sup_out = admin_pipeline.pipeline_candidate_transition(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{cid}/transition",
                self.super_token,
                {"to_stage": "on_hold", "reason": "Start date deferred by candidate", "manual_override": True},
            ),
            cid,
        )
        self.assertEqual(sup_out.status_code, 200)
        self.assertTrue(json.loads(sup_out.content)["data"]["event"]["metadata"]["manual_override"])

        # CandidateStageEvent immutability check (model save/delete + Django Admin)
        evt = CandidateStageEvent.objects.filter(candidate_id=cid).first()
        evt.reason = "Tampered"
        with self.assertRaises(ValidationError):
            evt.save()
        with self.assertRaises(ValidationError):
            evt.delete()

        evt_admin = django_admin.site._registry[CandidateStageEvent]
        super_req = self.factory.get("/admin/api/candidatestageevent/")
        super_req.user = MagicMock(is_active=True, is_staff=True, is_superuser=True)
        self.assertFalse(evt_admin.has_add_permission(super_req))
        self.assertFalse(evt_admin.has_change_permission(super_req))
        self.assertFalse(evt_admin.has_delete_permission(super_req))

        # Detail endpoint exposes assessments/history/notes/emails WITHOUT coords or raw tokens
        detail_resp = admin_pipeline.pipeline_candidate_detail(
            self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates/{cid}", self.reviewer_token),
            cid,
        )
        self.assertEqual(detail_resp.status_code, 200)
        raw_text = detail_resp.content.decode("utf-8")
        detail = json.loads(raw_text)["data"]
        self.assertEqual(len(detail["assessments"]["aptitude"]), 1)
        self.assertEqual(detail["assessments"]["aptitude"][0]["score"], 98.0)
        self.assertNotIn("23.023", raw_text)
        self.assertNotIn("72.571", raw_text)
        self.assertNotIn("secret-raw-token-never-expose", raw_text)
        self.assertNotIn("secret-hash-never-expose", raw_text)
        self.assertFalse(detail["proctoring_coordinates_exposed"])
        self.assertEqual(len(detail["stage_history"]), 9)  # initial + 7 steps + override

        # Audit logs recorded
        self.assertGreaterEqual(AdminAuditLog.objects.filter(action="candidate_stage_transition").count(), 8)

    def test_cross_session_isolation_search_filters_pagination_and_assignment(self):
        c1 = json.loads(self._create_candidate(name="Aarav Mehta", email="aarav@example.com", phone="9111122222").content)["data"]["candidate"]
        c2 = json.loads(self._create_candidate(name="Diya Rao", email="diya@example.com", phone="9333344444").content)["data"]["candidate"]
        c3 = json.loads(
            self._create_candidate(session_id=str(self.session_b.id), name="Kabir Nair", email="kabir@example.com", phone="9555566666").content
        )["data"]["candidate"]

        # Assign recruiter
        assign_resp = admin_pipeline.pipeline_candidate_assign(
            self._req(
                "POST",
                f"/api/v1/admin/recruitment/pipeline/candidates/{c1['id']}/assign",
                self.hm_token,
                {"assigned_recruiter_id": str(self.hm_user.id), "session_id": str(self.session_a.id)},
            ),
            c1["id"],
        )
        self.assertEqual(assign_resp.status_code, 200)
        self.assertEqual(json.loads(assign_resp.content)["data"]["assigned_recruiter_email"], "hm@between.indevs.in")

        # Cross-session IDOR blocked (c3 is in session_b, querying with session_a returns 404)
        idor_resp = admin_pipeline.pipeline_candidate_detail(
            self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates/{c3['id']}?session_id={self.session_a.id}", self.hm_token),
            c3["id"],
        )
        self.assertEqual(idor_resp.status_code, 404)

        # Move c2 to aptitude
        admin_pipeline.pipeline_candidate_transition(
            self._req("POST", f"/api/v1/admin/recruitment/pipeline/candidates/{c2['id']}/transition", self.hm_token, {"to_stage": "aptitude"}),
            c2["id"],
        )

        # Filter by session + search by phone digits
        list_phone = admin_pipeline.pipeline_candidates_root(
            self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates?session_id={self.session_a.id}&q=3334444", self.reviewer_token)
        )
        lp_data = json.loads(list_phone.content)["data"]
        self.assertEqual(lp_data["total"], 1)
        self.assertEqual(lp_data["items"][0]["id"], c2["id"])

        # Pagination + stage_counts across session_a
        p1 = admin_pipeline.pipeline_candidates_root(
            self._req("GET", f"/api/v1/admin/recruitment/pipeline/candidates?session_id={self.session_a.id}&page=1&page_size=1", self.reviewer_token)
        )
        p1_data = json.loads(p1.content)["data"]
        self.assertEqual(p1_data["total"], 2)
        self.assertEqual(p1_data["pages"], 2)
        self.assertEqual(len(p1_data["items"]), 1)
        self.assertEqual(p1_data["stage_counts"]["applied"], 1)
        self.assertEqual(p1_data["stage_counts"]["aptitude"], 1)

        # Mail history candidate_id filter works
        RecruitmentEmailLog.objects.create(
            candidate_id=c1["id"],
            recipient_email="aarav@example.com",
            subject="Welcome",
            status="sent",
        )
        hist = admin_mail_studio.recruitment_mail_history(
            self._req("GET", f"/api/v1/admin/recruitment/mail/history?candidate_id={c1['id']}", self.hm_token)
        )
        self.assertEqual(hist.status_code, 200)
        self.assertEqual(json.loads(hist.content)["data"]["total"], 1)
