"""
Phase 1 Automated Tests — Recruitment Schema, Templates, Bulk Mail & Storage Status
───────────────────────────────────────────────────────────────────────────────────
Runs strictly against an isolated in-memory SQLite database (zero Neon DB contact)
with mocked email sending (zero real emails dispatched).
"""

import json
import unittest
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.management import call_command
from django.test import RequestFactory, SimpleTestCase, override_settings
from jose import jwt

from api.models import (
    AdminAuditLog,
    Candidate,
    EmailTemplate,
    LocationMode,
    ProctoringRecording,
    RecruitmentEmailLog,
    RoundType,
    SessionRound,
    default_proctoring_policy,
    validate_proctoring_policy,
)
from api.services.recruitment_email_service import (
    DEFAULT_EMAIL_TEMPLATES,
    dispatch_recruitment_emails,
    ensure_default_templates,
    parse_and_validate_recipients,
    redact_tokens_in_text,
    render_recruitment_email,
    sanitize_template_html,
)
from api.services.storage_status import calculate_recording_quota, get_r2_storage_status
from api.views import admin_mail_studio


def _make_admin_jwt(email="admin@between.com", role="super_admin"):
    from api.decorators import JWT_ALGORITHM, JWT_SECRET

    payload = {
        "company_id": "admin",
        "email": email,
        "role": role,
        "is_admin": True,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


class Phase1PureLogicTests(SimpleTestCase):
    def test_default_proctoring_policy_sets_location_mode_required_gps(self):
        policy = default_proctoring_policy()
        self.assertEqual(policy["location_mode"], "required_gps")
        self.assertTrue(policy["location_purpose"])
        self.assertTrue(policy["location_alternative"])
        self.assertTrue(policy["require_camera"])
        self.assertTrue(policy["require_microphone"])
        self.assertEqual(policy["retention_days"], 30)

    def test_location_mode_choices_and_policy_validation(self):
        from django.core.exceptions import ValidationError

        modes = [choice[0] for choice in LocationMode.choices]
        self.assertEqual(modes, ["off", "coarse_ip", "optional_gps", "required_gps"])
        self.assertEqual(ProctoringRecording._meta.get_field("location_mode").default, "required_gps")
        self.assertEqual(
            [c[0] for c in ProctoringRecording._meta.get_field("location_mode").choices],
            ["off", "coarse_ip", "optional_gps", "required_gps"],
        )

        for mode in modes:
            validated = validate_proctoring_policy({"location_mode": mode})
            self.assertEqual(validated["location_mode"], mode)

        with self.assertRaises(ValidationError):
            validate_proctoring_policy({"location_mode": "invalid_gps_mode"})

        sr = SessionRound(
            round_type="mcq",
            round_number=1,
            name="Aptitude",
            proctoring_policy={"location_mode": "bad_mode"},
        )
        with self.assertRaises(ValidationError):
            sr.clean()

    def test_round_type_includes_human_interview(self):
        choices = dict(RoundType.choices)
        self.assertIn("mcq", choices)
        self.assertIn("coding", choices)
        self.assertIn("interview", choices)
        self.assertIn("human_interview", choices)

    def test_eight_default_templates_include_aptitude_preset(self):
        self.assertEqual(len(DEFAULT_EMAIL_TEMPLATES), 8)
        slugs = {t["slug"] for t in DEFAULT_EMAIL_TEMPLATES}
        self.assertEqual(
            slugs,
            {
                "aptitude",
                "coding",
                "ai_interview",
                "human_interview",
                "shortlisting",
                "offer",
                "rejection",
                "custom",
            },
        )
        apt = next(t for t in DEFAULT_EMAIL_TEMPLATES if t["slug"] == "aptitude")
        self.assertEqual(apt["default_values"]["role_title"], "Full Stack Developer Intern")
        self.assertEqual(apt["default_values"]["location"], "Remote")
        self.assertEqual(apt["default_values"]["stipend"], "₹10,000/month")

    def test_html_sanitization_and_xss_escaping(self):
        dirty = '<p onclick="alert(1)">Hello</p><script>evil()</script><a href="javascript:alert(2)">Link</a>'
        cleaned = sanitize_template_html(dirty)
        self.assertNotIn("<script", cleaned.lower())
        self.assertNotIn("onclick", cleaned.lower())
        self.assertNotIn("javascript:", cleaned.lower())

        rendered = render_recruitment_email(
            subject_template="Hi {{candidate_name}}\r\nBcc:evil@x.com",
            body_html_template="<p>Hi {{candidate_name}} — {{custom_message}}</p>",
            body_text_template="Hi {{candidate_name}}",
            variables={
                "candidate_name": "<img src=x onerror=alert(1)>",
                "custom_message": "Line 1\n<script>bad()</script>",
                "action_url": "https://between.indevs.in/test/entry?token=abc",
            },
            badge_text="Aptitude",
            cta_label="Start",
        )
        self.assertNotIn("\r", rendered["subject"])
        self.assertNotIn("\n", rendered["subject"])
        self.assertNotIn("<img src=x", rendered["html"])
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered["html"])
        self.assertNotIn("<script>bad()</script>", rendered["html"])

        with self.assertRaises(ValueError):
            render_recruitment_email(
                subject_template="Test",
                body_html_template="<p>Hi</p>",
                body_text_template="Hi",
                variables={"action_url": "javascript:alert(1)"},
            )

    def test_redact_tokens_in_text(self):
        html = '<a href="https://between.indevs.in/test/entry?token=secretTok123&round=1">Start</a>'
        redacted = redact_tokens_in_text(html)
        self.assertIn("token=[REDACTED]", redacted)
        self.assertNotIn("secretTok123", redacted)

    def test_parse_and_validate_recipients_dedups_and_flags_invalid(self):
        raw = (
            "Priya Sharma <Priya@Example.com>\n"
            "priya@example.com, "
            "rohan@example.com; "
            "not-an-email\n"
            "ROHAN@EXAMPLE.COM"
        )
        parsed = parse_and_validate_recipients(raw)
        self.assertEqual(parsed["total_input"], 5)
        self.assertEqual(len(parsed["valid"]), 2)
        self.assertEqual(parsed["valid"][0]["email"], "priya@example.com")
        self.assertEqual(parsed["valid"][0]["name"], "Priya Sharma")
        self.assertEqual(parsed["skipped_duplicates"], ["priya@example.com", "rohan@example.com"])
        self.assertEqual(len(parsed["invalid"]), 1)

    def test_storage_status_missing_r2_does_not_crash(self):
        with override_settings(
            PROCTORING_STORAGE_BACKEND="r2",
            R2_ENDPOINT_URL="",
            R2_BUCKET_NAME="",
            R2_ACCESS_KEY_ID="",
            R2_SECRET_ACCESS_KEY="",
        ):
            status = get_r2_storage_status()
            self.assertFalse(status["configured"])
            self.assertEqual(status["status"], "not_configured")
            self.assertEqual(len(status["missing_env_vars"]), 4)

    def test_bitrate_derived_recording_quota_exceeds_25mb_for_30min(self):
        q30 = calculate_recording_quota(30, video_bps=160000, audio_bps=32000, safety_multiplier=1.35)
        # 192 kbps * 1800s / 8 = 43.2 MB raw; * 1.35 + 2 MiB buffer ~= 60.4 MB
        self.assertGreater(q30["max_attempt_mb"], 55.0)
        self.assertEqual(q30["expected_chunks"], 60)

        q30_extra = calculate_recording_quota(30, extra_time_percent=50)
        self.assertGreater(q30_extra["max_attempt_bytes"], q30["max_attempt_bytes"])


class Phase1DatabaseAndAPITests(unittest.TestCase):
    """Uses isolated SQLite in-memory schema initialized via Django migrations (0001 -> 0042)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections
        cls.conn = connections["default"]
        if cls.conn.vendor != "sqlite":
            raise unittest.SkipTest("Phase 1 DB tests must run only under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        RecruitmentEmailLog.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        ensure_default_templates()

    def _auth_request(self, method, path, body=None, role="super_admin", email="admin@between.com"):
        token = _make_admin_jwt(email=email, role=role)
        kwargs = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if body is not None:
            fn = getattr(self.factory, method.lower())
            return fn(path, data=json.dumps(body), content_type="application/json", **kwargs)
        fn = getattr(self.factory, method.lower())
        return fn(path, **kwargs)

    def test_templates_seeded_and_crud_reset(self):
        self.assertEqual(EmailTemplate.objects.count(), 8)

        req = self._auth_request("GET", "/api/v1/admin/recruitment/templates")
        resp = admin_mail_studio.recruitment_templates_root(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)
        self.assertEqual(len(data["data"]["templates"]), 8)

        # Create custom template
        create_req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/templates",
            {
                "slug": "campus-drive",
                "name": "Campus Drive Invite",
                "template_type": "custom",
                "subject_template": "Campus Drive — {{role_title}}",
                "body_html_template": "<p>Welcome {{candidate_name}}</p><script>x()</script>",
            },
        )
        c_resp = admin_mail_studio.recruitment_templates_root(create_req)
        self.assertEqual(c_resp.status_code, 201)
        self.assertNotIn("<script", json.loads(c_resp.content)["data"]["body_html_template"].lower())

        # Edit and reset system template
        patch_req = self._auth_request(
            "PATCH",
            "/api/v1/admin/recruitment/templates/aptitude",
            {"subject_template": "Edited Subject — {{role_title}}"},
        )
        p_resp = admin_mail_studio.recruitment_template_detail(patch_req, "aptitude")
        self.assertEqual(p_resp.status_code, 200)
        self.assertEqual(
            json.loads(p_resp.content)["data"]["subject_template"],
            "Edited Subject — {{role_title}}",
        )

        reset_req = self._auth_request("POST", "/api/v1/admin/recruitment/templates/aptitude/reset", {})
        r_resp = admin_mail_studio.recruitment_template_reset(reset_req, "aptitude")
        self.assertEqual(r_resp.status_code, 200)
        self.assertIn("Aptitude Assessment", json.loads(r_resp.content)["data"]["subject_template"])

        EmailTemplate.objects.filter(slug="campus-drive").delete()

    def test_rbac_enforcement_and_storage_status_endpoint(self):
        unauth = self.factory.get("/api/v1/admin/recruitment/templates")
        self.assertEqual(admin_mail_studio.recruitment_templates_root(unauth).status_code, 401)

        reviewer_send = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {"recipients": ["a@example.com"]},
            role="reviewer",
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(reviewer_send).status_code, 403)

        support_tpl = self._auth_request("GET", "/api/v1/admin/recruitment/templates", role="support_admin")
        self.assertEqual(admin_mail_studio.recruitment_templates_root(support_tpl).status_code, 403)

        with override_settings(
            PROCTORING_STORAGE_BACKEND="r2",
            R2_ENDPOINT_URL="",
            R2_BUCKET_NAME="",
            R2_ACCESS_KEY_ID="",
            R2_SECRET_ACCESS_KEY="",
        ):
            reviewer_status = self._auth_request(
                "GET", "/api/v1/admin/recruitment/storage-status", role="reviewer"
            )
            st_resp = admin_mail_studio.recruitment_storage_status(reviewer_status)
            self.assertEqual(st_resp.status_code, 200)
            st_data = json.loads(st_resp.content)["data"]
            self.assertFalse(st_data["storage"]["configured"])
            self.assertEqual(st_data["default_location_mode"], "required_gps")
            self.assertEqual(
                st_data["supported_location_modes"],
                ["off", "coarse_ip", "optional_gps", "required_gps"],
            )

    def test_preview_returns_escaped_html_and_missing_vars(self):
        req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/preview",
            {
                "template_slug": "aptitude",
                "variables": {
                    "role_title": "Full Stack Developer Intern",
                    "location": "Remote",
                    "stipend": "₹10,000/month",
                    "custom_message": "<b>no raw html</b>",
                },
            },
        )
        resp = admin_mail_studio.recruitment_mail_preview(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)["data"]
        self.assertIn("₹10,000/month", data["html"])
        self.assertIn("&lt;b&gt;no raw html&lt;/b&gt;", data["html"])

    @patch("api.views.admin_mail_studio.redis_client")
    @patch("api.services.recruitment_email_service.send_email_with_metadata")
    def test_send_test_email_isolated_and_token_redacted(self, mock_send, mock_redis):
        mock_redis.incr.return_value = 1
        mock_send.return_value = {
            "ok": True,
            "outcome": "sent",
            "provider": "brevo",
            "provider_request_id": "test-req-1",
            "error": "",
        }

        req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send-test",
            {
                "template_slug": "aptitude",
                "test_email": "owner@between.com",
                "cta_url": "https://between.indevs.in/test/entry?token=topSecretToken999",
            },
        )
        resp = admin_mail_studio.recruitment_mail_send_test(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Candidate.objects.count(), 0)
        self.assertTrue(mock_send.call_args.kwargs["subject"].startswith("[TEST]"))

        log = RecruitmentEmailLog.objects.first()
        self.assertTrue(log.is_test_send)
        self.assertEqual(log.status, "test")
        self.assertIn("token=[REDACTED]", log.rendered_html)
        self.assertNotIn("topSecretToken999", log.rendered_html)

    @patch("api.views.admin_mail_studio.redis_client")
    @patch("api.services.recruitment_email_service.send_email_with_metadata")
    def test_bulk_send_dedup_partial_failure_and_rate_limit(self, mock_send, mock_redis):
        mock_redis.incr.return_value = 1
        mock_send.side_effect = [
            {"ok": True, "outcome": "sent", "provider": "brevo", "provider_request_id": "r1", "error": ""},
            {"ok": False, "outcome": "failed", "provider": "brevo", "provider_request_id": "", "error": "rejected"},
            {"ok": True, "outcome": "sent", "provider": "brevo", "provider_request_id": "r3", "error": ""},
        ]

        # Phase 3L: missing confirmed=True must be rejected with 400
        unconfirmed_req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {"template_slug": "aptitude", "recipients": ["one@example.com"]},
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(unconfirmed_req).status_code, 400)

        # Missing action_url on assessment template must be blocked
        no_url_req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {
                "template_slug": "aptitude",
                "confirmed": True,
                "recipients": ["one@example.com"],
            },
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(no_url_req).status_code, 400)

        # Shared tokenized URL across multiple recipients must be blocked
        shared_tok_req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {
                "template_slug": "aptitude",
                "confirmed": True,
                "cta_url": "https://between.indevs.in/test/entry?token=candASecret",
                "recipients": ["one@example.com", "two@example.com"],
            },
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(shared_tok_req).status_code, 400)

        req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {
                "template_slug": "shortlisting",
                "confirmed": True,
                "recipients": [
                    "One <one@example.com>",
                    "one@example.com",
                    "two@example.com",
                    "bad-email",
                    "three@example.com",
                ],
                "variables": {
                    "role_title": "Full Stack Developer Intern",
                    "location": "Remote",
                    "stipend": "₹10,000/month",
                },
            },
        )
        resp = admin_mail_studio.recruitment_mail_send(req)
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)["data"]
        self.assertEqual(data["total_input"], 5)
        self.assertEqual(data["unique_count"], 3)
        self.assertEqual(data["sent_count"], 2)
        self.assertEqual(data["failed_count"], 1)
        self.assertTrue(data["partial_failure"])
        self.assertEqual(data["skipped_duplicates"], ["one@example.com"])
        self.assertEqual(len(data["invalid_recipients"]), 1)

        # History endpoint filters
        hist_req = self._auth_request("GET", "/api/v1/admin/recruitment/mail/history?status=failed")
        hist_resp = admin_mail_studio.recruitment_mail_history(hist_req)
        self.assertEqual(hist_resp.status_code, 200)
        hist_items = json.loads(hist_resp.content)["data"]["items"]
        self.assertEqual(len(hist_items), 1)
        self.assertEqual(hist_items[0]["recipient_email"], "two@example.com")

        # Rate limit triggered
        mock_redis.incr.return_value = 99
        mock_redis.ttl.return_value = 120
        rl_req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {"confirmed": True, "recipients": ["x@example.com"]},
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(rl_req).status_code, 429)

    @patch("api.views.admin_mail_studio.redis_client")
    @override_settings(RECRUITMENT_BULK_MAX_RECIPIENTS=2)
    def test_bulk_send_enforces_batch_cap(self, mock_redis):
        mock_redis.incr.return_value = 1
        req = self._auth_request(
            "POST",
            "/api/v1/admin/recruitment/mail/send",
            {"confirmed": True, "recipients": ["a@example.com", "b@example.com", "c@example.com"]},
        )
        self.assertEqual(admin_mail_studio.recruitment_mail_send(req).status_code, 400)

    def test_validate_test_token_returns_default_required_gps_policy(self):
        import sys
        from datetime import timedelta
        from django.utils import timezone
        from api.models import ApplicantRoundAttempt, Company, Session

        # Stub agents.interview_agent if local env has httpx>=0.28 with openai==1.30.1
        fake_interview_mod = MagicMock()
        with patch.dict(sys.modules, {"agents.interview_agent": fake_interview_mod}):
            from api.views import round_views

        company = Company.objects.create(name="Between", email="hiring@between.indevs.in", password_hash="x")
        session = Session.objects.create(
            company=company, name="Intern Drive", job_title="Full Stack Developer Intern", job_description="JD"
        )
        sr = SessionRound.objects.create(session=session, round_type="mcq", round_number=1, name="Aptitude")
        self.assertEqual(sr.proctoring_policy["location_mode"], "required_gps")

        cand = Candidate.objects.create(session=session, name="Priya", email="priya@example.com")
        attempt = ApplicantRoundAttempt.objects.create(
            candidate=cand,
            round=sr,
            access_token="tok-required-gps-test",
            token_hash=__import__("api.services.assessment_invitation_service", fromlist=["hash_invitation_token"]).hash_invitation_token("tok-required-gps-test"),
            token_expires_at=timezone.now() + timedelta(days=3),
            status="pending",
        )
        req = self.factory.post(
            "/api/v1/test/validate-token",
            data=json.dumps({"token": attempt.access_token}),
            content_type="application/json",
        )
        resp = round_views.validate_test_token(req)
        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)["data"]
        self.assertEqual(payload["location_mode"], "required_gps")
        self.assertTrue(payload["location_purpose"])
        self.assertTrue(payload["location_alternative"])

    @patch("api.views.admin_mail_studio.redis_client")
    @patch("api.services.recruitment_email_service.send_email_with_metadata")
    def test_phase3m_allow_missing_action_url_override_blocked(self, mock_send, mock_redis):
        """Phase 3M: client-supplied allow_missing_action_url cannot bypass assessment URL guards."""
        mock_redis.incr.return_value = 1
        mock_send.return_value = {
            "ok": True,
            "outcome": "sent",
            "provider": "brevo",
            "provider_request_id": "p3m-req",
            "error": "",
        }

        # 1. Missing URL on send-bulk assessment template fails even with allow_missing_action_url=True
        r_bulk_missing = admin_mail_studio.recruitment_mail_send(
            self._auth_request(
                "POST",
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "aptitude",
                    "confirmed": True,
                    "recipients": ["alice@example.com"],
                    "allow_missing_action_url": True,
                },
            )
        )
        self.assertEqual(r_bulk_missing.status_code, 400)
        self.assertEqual(json.loads(r_bulk_missing.content)["data"]["code"], "missing_action_url")

        # 2. Missing URL on send-test assessment template also fails even with allow_missing_action_url=True
        r_test_missing = admin_mail_studio.recruitment_mail_send_test(
            self._auth_request(
                "POST",
                "/api/v1/admin/recruitment/mail/send-test",
                {
                    "template_slug": "coding",
                    "test_email": "owner@between.com",
                    "allow_missing_action_url": True,
                },
            )
        )
        self.assertEqual(r_test_missing.status_code, 400)
        self.assertEqual(json.loads(r_test_missing.content)["data"]["code"], "missing_action_url")

        # 3. Shared token URL across 2 recipients fails
        r_shared = admin_mail_studio.recruitment_mail_send(
            self._auth_request(
                "POST",
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "aptitude",
                    "confirmed": True,
                    "items": [
                        {"name": "A", "email": "a@example.com", "cta_url": "https://between.indevs.in/test/entry?token=sameTok123"},
                        {"name": "B", "email": "b@example.com", "cta_url": "https://between.indevs.in/test/entry?token=sameTok123"},
                    ],
                },
            )
        )
        self.assertEqual(r_shared.status_code, 400)
        self.assertEqual(json.loads(r_shared.content)["data"]["code"], "shared_token_url_forbidden")

        # 4. Valid unique per-recipient URLs succeed
        r_unique = admin_mail_studio.recruitment_mail_send(
            self._auth_request(
                "POST",
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "aptitude",
                    "confirmed": True,
                    "items": [
                        {"name": "A", "email": "a@example.com", "cta_url": "https://between.indevs.in/test/entry?token=tokA123"},
                        {"name": "B", "email": "b@example.com", "cta_url": "https://between.indevs.in/test/entry?token=tokB456"},
                    ],
                },
            )
        )
        self.assertEqual(r_unique.status_code, 200)
        self.assertEqual(json.loads(r_unique.content)["data"]["sent_count"], 2)

        # 5. Non-invitation template without CTA continues to work
        r_non_inv = admin_mail_studio.recruitment_mail_send(
            self._auth_request(
                "POST",
                "/api/v1/admin/recruitment/mail/send",
                {
                    "template_slug": "shortlisting",
                    "confirmed": True,
                    "recipients": [{"name": "Carol", "email": "carol@example.com"}],
                },
            )
        )
        self.assertEqual(r_non_inv.status_code, 200)
        self.assertEqual(json.loads(r_non_inv.content)["data"]["sent_count"], 1)
