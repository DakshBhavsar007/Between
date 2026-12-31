"""Phase 3G failing-before / passing-after regression tests on hotfix/security-head."""

import io
import json
import os
import secrets
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.utils import timezone
from jose import jwt

from api import apps as api_apps
from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    CodingProblem,
    Company,
    DeveloperAccount,
    EmbedToken,
    IngestJob,
    JobApplication,
    JobSeekerAccount,
    MCQQuestion,
    Notification,
    ProctoringConsent,
    Session,
    SessionRound,
    SupportTicket,
)
from api.services.assessment_invitation_service import issue_round_invitation
from api.views import (
    admin_views,
    apikey_auth,
    companies,
    export,
    ingest,
    ml_views,
    recruiter_auth,
    recruiter_billing,
    reviews,
    round_views,
    seeker_auth,
    seeker_billing,
    seeker_jobs,
)
from api.views.developer import (
    auth as dev_auth,
    billing as dev_billing,
    embed as dev_embed,
    keys as dev_keys,
)


class HotfixPhase3GTests(TestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.company_a = Company.objects.create(
            name="Comp A",
            email=f"ca-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=recruiter_auth.pwd_context.hash("PassA123!"),
        )
        self.key_a = APIKey.objects.create(
            company=self.company_a,
            key_name="KA",
            secret_key=f"sk_a_{uuid.uuid4().hex}",
            public_key=f"pk_a_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.company_b = Company.objects.create(
            name="Comp B",
            email=f"cb-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=recruiter_auth.pwd_context.hash("PassB123!"),
        )
        self.key_b = APIKey.objects.create(
            company=self.company_b,
            key_name="KB",
            secret_key=f"sk_b_{uuid.uuid4().hex}",
            public_key=f"pk_b_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.seeker = JobSeekerAccount.objects.create(
            full_name="Seeker One",
            email=f"sk-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=seeker_auth.pwd_context.hash("Seek1234!"),
            skills=["Java"],
            is_active=True,
        )
        self.dev = DeveloperAccount.objects.create(
            company_name="Dev Co",
            full_name="Dev One",
            email=f"dv-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=dev_auth.pwd_context.hash("DevPass1!"),
        )
        self.session_a = Session.objects.create(
            company=self.company_a,
            name="Sess A",
            job_title="Python Dev",
            job_description="Django APIs",
            status="active",
            criteria={"required_skills": ["Python", "Django", "Postgres"], "min_match_score": 80},
            rounds=[{"order": 1, "name": "Coding", "round_type": "coding"}],
        )
        self.session_draft = Session.objects.create(
            company=self.company_a,
            name="Draft Sess",
            job_title="Secret Role",
            job_description="Confidential internal JD",
            status="draft",
        )
        self.cand_a = Candidate.objects.create(
            session=self.session_a,
            name="=CMD|' /C calc'!A0",
            email=f"cand-{uuid.uuid4().hex[:6]}@example.com",
            status="new",
            current_round_index=1,
            match_score=50.0,
        )
        self.app_a = JobApplication.objects.create(
            seeker=self.seeker,
            session=self.session_a,
            candidate=self.cand_a,
            status="applied",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session_a, round_type="mcq", round_number=1, name="MCQ", time_limit_minutes=30, passing_score=50,
            proctoring_policy={"location_mode": "off"},
        )
        self.round_coding = SessionRound.objects.create(
            session=self.session_a,
            round_type="coding",
            round_number=2,
            name="Coding",
            time_limit_minutes=30,
            passing_score=50,
            proctoring_policy={"location_mode": "off"},
            coding_problems=[{"slug": "two-sum"}],
        )
        self.round_iv = SessionRound.objects.create(
            session=self.session_a,
            round_type="interview",
            round_number=3,
            name="Interview",
            time_limit_minutes=30,
            passing_score=50,
            proctoring_policy={"location_mode": "off"},
            interview_questions=[{"q": "Explain GIL", "expected_keywords": ["lock"]}],
        )
        self.q_mcq = MCQQuestion.objects.create(
            category="general", question_text="2+2?", options={"A": "4", "B": "5"}, correct_option="A"
        )
        self.problem = CodingProblem.objects.create(
            slug=f"p3g-{uuid.uuid4().hex[:6]}",
            title="Sum",
            difficulty="Easy",
            description="Return sum",
            starter_code={"python": "def solve(x): return x"},
            test_cases=[{"input": {"x": 1}, "expected_output": 1}],
        )

    def _rec_jwt(self, comp=None):
        c = comp or self.company_a
        return jwt.encode({"company_id": str(c.id), "email": c.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _seek_jwt(self):
        return jwt.encode({"seeker_id": str(self.seeker.id), "email": self.seeker.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _dev_jwt(self, dev=None):
        d = dev or self.dev
        return jwt.encode({"developer_id": str(d.id), "email": d.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _admin_jwt(self, role="super_admin"):
        return jwt.encode({"is_admin": True, "email": "admin@between.com", "role": role, "exp": timezone.now() + timedelta(minutes=20)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _attempt(self, sr, status="in_progress", started_min=5, submitted_at=None, cand=None):
        c = cand or self.cand_a
        att, raw_tok, _ = issue_round_invitation(c, sr)
        att.status = status
        att.started_at = timezone.now() - timedelta(minutes=started_min)
        att.submitted_at = submitted_at
        att.save(update_fields=["status", "started_at", "submitted_at"])
        ProctoringConsent.objects.create(
            candidate=c,
            attempt=att,
            policy_version="v1",
            location_mode="off",
            location_purpose="Not required",
            consent_camera=True,
            consent_microphone=True,
            consent_location=False,
            consent_recording=True,
            accepted_at=timezone.now(),
        )
        return att, raw_tok

    # 1. mock_switch_round disabled
    def test_01_mock_switch_round_disabled(self):
        att, _ = self._attempt(self.round_mcq, status="submitted", submitted_at=timezone.now())
        r = round_views.mock_switch_round(
            self.factory.post(
                "/api/v1/test/mock-switch-round",
                data=json.dumps({"candidate_id": str(self.cand_a.id), "round_number": 1}),
                content_type="application/json",
            )
        )
        self.assertEqual(r.status_code, 401)
        att.refresh_from_db()
        self.assertEqual(att.status, "submitted")

    # 2. finalize_interview guards + neutral response + keeps recruiter DB data
    def test_02_finalize_interview_guards_and_neutral_response(self):
        fake_agent = MagicMock()
        fake_agent.generate_interview_summary.return_value = {
            "overall_score": 84,
            "detailed_summary": "Strong Python.",
            "recommendation": "Proceed",
            "hiring_likelihood": "High",
        }
        att, tok = self._attempt(self.round_iv)
        with patch.object(round_views, "InterviewAgent", return_value=fake_agent), \
             patch.object(round_views, "send_round_completed_to_recruiter"):
            r = round_views.finalize_interview(
                self.factory.post("/api/v1/test/finalize-interview", data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok}")
            )
        self.assertEqual(r.status_code, 200)
        body = json.loads(r.content)["data"]
        for forbidden in ("overall_score", "detailed_summary", "recommendation", "hiring_likelihood"):
            self.assertNotIn(forbidden, body)
        att.refresh_from_db()
        self.assertEqual(att.status, "submitted")
        self.assertEqual(att.interview_score, 84)
        self.assertEqual(att.interview_summary, "Strong Python.")

        # Replay rejected 409
        r_dup = round_views.finalize_interview(
            self.factory.post("/api/v1/test/finalize-interview", data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok}")
        )
        self.assertEqual(r_dup.status_code, 409)

        # Wrong round type rejected 403
        _, tok_m = self._attempt(self.round_mcq)
        self.assertEqual(
            round_views.finalize_interview(
                self.factory.post("/api/v1/test/finalize-interview", data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok_m}")
            ).status_code,
            403,
        )

    # 3. Task 3: submit_coding with execution disabled
    def test_03_submit_coding_execution_disabled_safe_manual_review(self):
        self.round_coding.coding_problems = [{"slug": self.problem.slug}]
        self.round_coding.save(update_fields=["coding_problems"])
        att, tok = self._attempt(self.round_coding)
        self.assertFalse(hasattr(round_views, "send_round_score_to_seeker"))
        with patch("api.services.email_service.send_round_score_to_seeker") as mock_cand_mail, \
             patch.object(round_views, "send_round_completed_to_recruiter") as mock_rec_mail:
            r = round_views.submit_coding(
                self.factory.post(
                    "/api/v1/test/submit-coding",
                    data=json.dumps({
                        "submissions": [
                            {"slug": self.problem.slug, "language": "python", "code": "def solve(x): return x", "all_passed": True, "score": 100}
                        ]
                    }),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok}",
                )
            )
        self.assertEqual(r.status_code, 200)
        body = json.loads(r.content)["data"]
        self.assertNotIn("score", body)
        self.assertNotIn("passed_count", body)
        self.assertEqual(body.get("verification_status"), "pending_verification")
        att.refresh_from_db()
        self.assertEqual(att.status, "submitted")
        self.assertIsNone(att.coding_score)
        self.assertIsNone(att.overall_score)
        self.assertEqual(len(att.coding_submissions), 1)
        self.assertEqual(att.coding_submissions[0]["code"], "def solve(x): return x")
        self.assertNotIn("all_passed", att.coding_submissions[0])
        self.cand_a.refresh_from_db()
        self.app_a.refresh_from_db()
        self.assertEqual(self.cand_a.status, "new")
        self.assertEqual(self.cand_a.current_round_index, 1)
        self.assertEqual(self.app_a.status, "applied")
        mock_cand_mail.assert_not_called()
        if mock_rec_mail.called:
            self.assertIsNone(mock_rec_mail.call_args.kwargs.get("score"))

    # 4. submit_mcq & mock_submit & auto_progress_candidate
    def test_04_submit_mcq_mock_submit_and_auto_progress_disabled(self):
        att_m, tok_m = self._attempt(self.round_mcq)
        att_m.mcq_questions_served = [str(self.q_mcq.id)]
        att_m.save(update_fields=["mcq_questions_served"])
        self.assertFalse(hasattr(round_views, "send_round_score_to_seeker"))
        with patch("api.services.email_service.send_round_score_to_seeker") as mock_cand_mail, \
             patch.object(round_views, "send_round_completed_to_recruiter"):
            r_m = round_views.submit_mcq(
                self.factory.post(
                    "/api/v1/test/submit-mcq",
                    data=json.dumps({"answers": {str(self.q_mcq.id): "B"}}),
                    content_type="application/json",
                    HTTP_AUTHORIZATION=f"Bearer {tok_m}",
                )
            )
        self.assertEqual(r_m.status_code, 200)
        self.assertNotIn("score", json.loads(r_m.content)["data"])
        mock_cand_mail.assert_not_called()
        self.cand_a.refresh_from_db()
        self.assertEqual(self.cand_a.status, "new")  # NOT auto-rejected!

        # Forged mock_submit cannot score or reject
        att_c, tok_c = self._attempt(self.round_coding)
        r_ms = round_views.mock_submit(
            self.factory.post("/api/v1/test/mock-submit", data=json.dumps({"score": 100}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok_c}")
        )
        self.assertEqual(r_ms.status_code, 200)
        att_c.refresh_from_db()
        self.assertIsNone(att_c.coding_score)
        self.assertIsNone(att_c.overall_score)
        self.assertNotIn("score", json.loads(r_ms.content)["data"])

        # Direct auto_progress_candidate is a safe no-op
        round_views.auto_progress_candidate(self.cand_a, self.session_a, 0)
        self.cand_a.refresh_from_db()
        self.assertEqual(self.cand_a.status, "new")

    # 5. create_session_rounds refuses cascade deletion when attempts exist
    def test_05_create_session_rounds_blocks_destructive_replace(self):
        self._attempt(self.round_mcq)
        r = round_views.create_session_rounds(
            self.factory.post(
                f"/api/v1/sessions/{self.session_a.id}/rounds",
                data=json.dumps({"rounds": [{"name": "New", "round_type": "mcq"}]}),
                content_type="application/json",
                HTTP_X_API_KEY=self.key_a.secret_key,
            ),
            str(self.session_a.id),
        )
        self.assertEqual(r.status_code, 409)
        self.assertEqual(ApplicantRoundAttempt.objects.filter(candidate=self.cand_a).count(), 1)

    # 6. get_applicant_results hides raw access_token
    def test_06_get_applicant_results_omits_access_token(self):
        self._attempt(self.round_mcq)
        r = round_views.get_applicant_results(
            self.factory.get(f"/api/v1/sessions/{self.session_a.id}/applicant-results", HTTP_X_API_KEY=self.key_a.secret_key),
            str(self.session_a.id),
        )
        self.assertEqual(r.status_code, 200)
        att_json = json.loads(r.content)["data"][0]["attempts"][0]
        self.assertIn("attempt_id", att_json)
        self.assertNotIn("access_token", att_json)

    # 7. generate-key requires recruiter JWT
    def test_07_generate_key_requires_recruiter_jwt(self):
        r = apikey_auth.generate_key_endpoint(
            self.factory.post(
                "/api/v1/auth/generate-key",
                data=json.dumps({"user_id": str(self.company_a.id)}),
                content_type="application/json",
            )
        )
        self.assertEqual(r.status_code, 401)

    # 8. export IDOR + CSV formula neutralization
    def test_08_export_ownership_and_csv_neutralization(self):
        r_idor = export.export_candidates(
            self.factory.get(f"/api/v1/sessions/{self.session_a.id}/export/candidates", HTTP_X_API_KEY=self.key_b.secret_key),
            str(self.session_a.id),
        )
        self.assertEqual(r_idor.status_code, 403)
        r_ok = export.export_candidates(
            self.factory.get(f"/api/v1/sessions/{self.session_a.id}/export/candidates", HTTP_X_API_KEY=self.key_a.secret_key),
            str(self.session_a.id),
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("'=CMD", r_ok.content.decode("utf-8"))

    # 9. ingest IDOR + get_job_status + path traversal
    def test_09_ingest_ownership_and_traversal_blocked(self):
        job = IngestJob.objects.create(session=self.session_a, type="upload", status="pending", total_files=1)
        r_st = ingest.get_job_status(
            self.factory.get(f"/api/v1/ingest/status/{job.id}", HTTP_X_API_KEY=self.key_b.secret_key),
            str(job.id),
        )
        self.assertEqual(r_st.status_code, 403)
        r_up = ingest.upload_resumes(
            self.factory.post(
                "/api/v1/ingest/upload",
                {"session_id": str(self.session_a.id), "files": SimpleUploadedFile("r.txt", b"resume", content_type="text/plain")},
                HTTP_X_API_KEY=self.key_b.secret_key,
            )
        )
        self.assertEqual(r_up.status_code, 403)
        # Path traversal filename rejected / stripped before disk write
        r_trav = ingest.upload_resumes(
            self.factory.post(
                "/api/v1/ingest/upload",
                {"session_id": "../../outside", "files": SimpleUploadedFile("r.txt", b"resume", content_type="text/plain")},
                HTTP_X_API_KEY=self.key_a.secret_key,
            )
        )
        self.assertEqual(r_trav.status_code, 400)

    # 10. Billing mock-order bypass closed on all 3 portals
    def test_10_billing_rejects_mock_order_bypass(self):
        payload = {"razorpay_payment_id": "pay_1", "razorpay_order_id": "order_mock_evil", "razorpay_signature": "fake", "plan": "enterprise"}
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "k", "RAZORPAY_KEY_SECRET": "real_secret"}, clear=False):
            r1 = recruiter_billing.verify_payment(
                self.factory.post("/api/v1/billing/verify-payment", data=json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt()}")
            )
            self.assertEqual(r1.status_code, 400)
            r2 = seeker_billing.verify_payment(
                self.factory.post("/api/v1/seeker/billing/verify-payment", data=json.dumps({**payload, "plan": "premium"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt()}")
            )
            self.assertEqual(r2.status_code, 400)
            r3 = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt()}")
            )
            self.assertEqual(r3.status_code, 400)

    # 11. Embed token domain bypass & JWT escalation closed
    def test_11_embed_domain_and_scope_isolation(self):
        et = EmbedToken.objects.create(developer=self.dev, token=f"emb_{uuid.uuid4().hex}", allowed_domain="app.example.com", is_active=True)
        # Missing origin rejected
        r_no_orig = dev_embed.validate_embed_token(self.factory.get(f"/api/developer/embed/validate?token={et.token}"))
        self.assertEqual(r_no_orig.status_code, 403)
        # Substring spoof rejected
        r_spoof = dev_embed.validate_embed_token(self.factory.get(f"/api/developer/embed/validate?token={et.token}", HTTP_ORIGIN="https://app.example.com.evil.com"))
        self.assertEqual(r_spoof.status_code, 403)
        # Valid origin issues scoped JWT rejected by require_developer_jwt
        r_ok = dev_embed.validate_embed_token(self.factory.get(f"/api/developer/embed/validate?token={et.token}", HTTP_ORIGIN="https://app.example.com"))
        self.assertEqual(r_ok.status_code, 200)
        emb_jwt = json.loads(r_ok.content)["data"]["jwt"]
        r_esc = dev_keys.keys_root(self.factory.get("/api/developer/keys", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}"))
        self.assertEqual(r_esc.status_code, 403)

    # 12. Developer signup tier & login is_banned check
    def test_12_developer_signup_tier_and_banned_check(self):
        email = f"newdev-{uuid.uuid4().hex[:6]}@example.com"
        r_reg = dev_auth.register(
            self.factory.post("/api/developer/auth/register", data=json.dumps({"company_name": "Evil", "email": email, "password": "Password1!", "tier": "enterprise"}), content_type="application/json")
        )
        self.assertEqual(r_reg.status_code, 200)
        d = DeveloperAccount.objects.get(email=email)
        self.assertEqual(d.tier, "free")
        self.assertFalse(d.is_verified)

        d.is_banned = True
        d.save(update_fields=["is_banned"])
        r_log = dev_auth.login(
            self.factory.post("/api/developer/auth/login", data=json.dumps({"email": email, "password": "Password1!"}), content_type="application/json")
        )
        self.assertEqual(r_log.status_code, 403)

    # 13. Recruiter signup unverified + SVG blocked + Seeker resume_file_path ignored
    def test_13_signup_flags_svg_and_resume_path(self):
        remail = f"newrec-{uuid.uuid4().hex[:6]}@example.com"
        r_rec = recruiter_auth.register(
            self.factory.post("/api/v1/auth/register", data=json.dumps({"name": "R", "email": remail, "password": "Password1!", "email_verified": True}), content_type="application/json")
        )
        self.assertEqual(r_rec.status_code, 200)
        self.assertFalse(Company.objects.get(email=remail).email_verified)

        r_svg = recruiter_auth.upload_logo(
            self.factory.post("/api/v1/auth/upload-logo", {"logo": SimpleUploadedFile("x.svg", b"<svg onload=alert(1)></svg>", content_type="image/svg+xml")}, HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt()}")
        )
        self.assertEqual(r_svg.status_code, 400)

        semail = f"newseek-{uuid.uuid4().hex[:6]}@example.com"
        r_sk = seeker_auth.register(
            self.factory.post("/api/v1/seeker/auth/register", data=json.dumps({"full_name": "S", "email": semail, "password": "Password1!", "resume_file_path": "/etc/passwd", "email_verified": True}), content_type="application/json")
        )
        self.assertEqual(r_sk.status_code, 201)
        s = JobSeekerAccount.objects.get(email=semail)
        self.assertNotEqual(s.resume_file_path, "/etc/passwd")
        self.assertFalse(s.email_verified)

        # Unverified seeker JWT cannot cross-login into recruiter/developer account
        unverified_jwt = jwt.encode(
            {"seeker_id": str(s.id), "email": semail, "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        r_cp = recruiter_auth.cross_portal_login(
            self.factory.post(
                "/api/v1/auth/cross-login",
                data=json.dumps({"token": unverified_jwt, "target_role": "recruiter"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_cp.status_code, 403)

    # 14. seeker_jobs apply_job no auto-reject & ml_views draft block & companies no email
    def test_14_no_auto_reject_and_public_privacy(self):
        self.seeker.resume_data = {"skills": ["Java"], "experience": []}
        self.seeker.save(update_fields=["resume_data"])
        sess2 = Session.objects.create(
            company=self.company_a, name="Sess 2", job_title="Rust Dev", job_description="Rust", status="active",
            criteria={"required_skills": ["Rust", "Kubernetes"], "min_match_score": 90},
        )
        with patch("api.services.email_service.send_email", return_value=True):
            r_app = seeker_jobs.apply_job(
                self.factory.post(f"/api/v1/seeker/jobs/{sess2.id}/apply", data=json.dumps({}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt()}"),
                str(sess2.id),
            )
        self.assertEqual(r_app.status_code, 201)
        cand2 = Candidate.objects.get(session=sess2, email=self.seeker.email)
        self.assertNotEqual(cand2.status, "rejected")

        r_ml = ml_views.ats_score_view(
            self.factory.post("/api/v1/seeker/ats-score", data=json.dumps({"resume_text": "hi", "job_id": str(self.session_draft.id)}), content_type="application/json")
        )
        self.assertEqual(r_ml.status_code, 404)

        r_pub = companies.public_list_companies(self.factory.get("/api/v1/public/companies"))
        self.assertEqual(r_pub.status_code, 200)
        for item in json.loads(r_pub.content)["data"]["companies"]:
            self.assertNotIn("email", item)

        self.assertEqual(reviews._sanitize_avatar("javascript:alert(1)"), "")

    # 15. Admin ban typo + public_ticket_lookup IDOR/oracle
    def test_15_admin_ban_action_and_ticket_privacy(self):
        r_ban = admin_views.ban_unban_user(
            self.factory.post(
                "/api/v1/admin/users/ban",
                data=json.dumps({"type": "seeker", "id": str(self.seeker.id), "action": "typo"}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}",
            )
        )
        self.assertEqual(r_ban.status_code, 400)

        t = SupportTicket.objects.create(name="Victim", email="victim@example.com", subject="Help", message="Private", status="open")
        r_lk = admin_views.public_ticket_lookup(self.factory.get(f"/api/v1/support/lookup?email=victim@example.com"))
        self.assertEqual(r_lk.status_code, 400)
        r_rep = admin_views.public_ticket_reply(
            self.factory.post(f"/api/v1/support/ticket/{t.id}/reply", data=json.dumps({"message": "spoof"}), content_type="application/json"),
            str(t.id),
        )
        self.assertEqual(r_rep.status_code, 400)
        # Wrong email cannot read or reply to victim ticket
        r_lk_wrong = admin_views.public_ticket_lookup(self.factory.get(f"/api/v1/support/lookup?ticket_id={t.id}&email=attacker@example.com"))
        self.assertEqual(r_lk_wrong.status_code, 200)
        self.assertEqual(json.loads(r_lk_wrong.content)["data"]["tickets"], [])
        r_rep_wrong = admin_views.public_ticket_reply(
            self.factory.post(f"/api/v1/support/ticket/{t.id}/reply", data=json.dumps({"message": "spoof", "email": "attacker@example.com"}), content_type="application/json"),
            str(t.id),
        )
        self.assertEqual(r_rep_wrong.status_code, 404)

    # 16. apps.py ensure_default_superuser does NOT reset existing password
    def test_16_ensure_default_superuser_does_not_reset_password(self):
        u, _ = User.objects.get_or_create(username="admin", defaults={"email": "admin@between.com"})
        u.set_password("KeepMyPassword1!")
        u.is_staff = True
        u.is_superuser = True
        u.save()
        api_apps.ensure_default_superuser()
        u.refresh_from_db()
        self.assertTrue(u.check_password("KeepMyPassword1!"))
