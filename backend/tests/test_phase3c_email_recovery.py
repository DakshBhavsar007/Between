"""
Phase 3C.5 — Email Dispatch Recovery & Operational Reliability Tests
────────────────────────────────────────────────────────────────────
Covers Scenarios A–E strictly against isolated in-memory SQLite (zero Neon DB,
zero real emails, zero real Zoho HTTP calls):

- Scenario A: Stale `sending` row flagged `stale_sending=True`, surfaced in
  `failed_email_delivery` bucket (preserving stored `release_state="released"`),
  and blocks blind retry with 409 (`stale_sending=True`). Fresh `sending` row
  remains `stale_sending=False` and still blocks resend (409).
- Scenario B: HTTP 4xx/5xx provider rejection & ConnectError/ConnectTimeout
  classify as `outcome="failed"`, persist `email_status="failed"`, return HTTP 502,
  and allow safe retry that succeeds and preserves `original_email_idempotency_key`.
- Scenario C: Crash-after-accept (`sending`) reconciled via `mark_sent` with
  Zoho `provider_request_id` -> `email_status="sent"`, audited, blocks resend (409).
  Also verifies invalid state / missing reason / invalid resolution guards.
- Scenario D: `httpx.TimeoutException` (plus ReadTimeout/WriteTimeout) classifies
  as `outcome="unknown"`, sets `email_status="unknown_delivery"`, logs
  `RecruitmentEmailLog.status="failed"` with `delivery_outcome="unknown"` and
  `"Delivery outcome unknown after timeout"`, returns HTTP 504, blocks blind retry
  (409), and requires BOTH `confirm_possible_duplicate=True` and non-empty
  `override_reason` (with duplicate-override audit log).
- Scenario E: `reconcile_email_delivery` `mark_failed_for_retry` unlocks retry
  cleanly; `reviewer` and `support_admin` denied (403); `provider_request_id` from
  mocked Zoho 2xx response persisted to `RecruitmentEmailLog.provider_request_id`;
  `zeptomail_backend` logs/results leak zero secrets, subjects/OTPs, or raw email
  local parts; slow-worker late outcome never downgrades reconciled `"sent"`;
  `email_service.send_email()` preserves boolean delegation contract.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
import json
import unittest
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMessage
from django.test import RequestFactory, override_settings
from django.utils import timezone
import httpx
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    AdminAuditLog,
    AdminUser,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    MCQQuestion,
    RecruitmentEmailLog,
    Session,
    SessionRound,
    VerificationReview,
)
from api.services import email_service
from api.services.assessment_result_release_service import (
    ResultReleaseError,
    approve_result_release,
    compute_queue_bucket,
    compute_release_state,
    get_release_meta,
    is_attempt_released_to_candidate,
    is_email_sending_stale,
    mark_attempt_evaluated,
    reconcile_email_delivery,
    send_approved_result_email,
    serialize_review_detail,
    serialize_review_summary,
)
from api.services.zeptomail_backend import (
    DEFAULT_ZOHO_CPAAS_API_URL,
    ZohoCPaaSEmailBackend,
    ZohoCPaaSError,
)
from api.views import admin_reviews

FAKE_TOKEN = "fake-zoho-secret-token-3c5-999"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"


def _make_admin_jwt(email: str, role: str) -> str:
    return jwt.encode(
        {
            "company_id": "admin",
            "email": email,
            "role": role,
            "is_admin": True,
            "exp": datetime.now(dt_timezone.utc) + timedelta(hours=2),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


def _make_mock_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


def _make_response(status_code=200, json_body=None, json_raises=False):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    if json_raises:
        resp.json.side_effect = ValueError("No JSON")
    else:
        resp.json.return_value = json_body if json_body is not None else {}
    return resp


class Phase3CEmailRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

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
            name="Between AI",
            email="hiring@between.indevs.in",
            password_hash="hash",
        )
        self.session = Session.objects.create(
            company=self.company,
            name="Phase 3C Drive",
            job_title="Backend Engineer",
            job_description="Build reliable services",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_type="mcq",
            round_number=1,
            name="Aptitude",
            passing_score=50,
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Rohan Mehta",
            email="rohan.secret@example.org",
            normalized_email="rohan.secret@example.org",
            pipeline_stage="aptitude",
            status="new",
        )
        self.q1 = MCQQuestion.objects.create(
            category="aptitude",
            question_text="2+2=?",
            options={"A": "4", "B": "5"},
            correct_option="A",
        )

        for email, role in [
            ("super@between.indevs.in", "super_admin"),
            ("hm@between.indevs.in", "hiring_manager"),
            ("rev@between.indevs.in", "reviewer"),
            ("sup@between.indevs.in", "support_admin"),
        ]:
            AdminUser.objects.create(
                email=email,
                full_name=role,
                password_hash="hash",
                role=role,
                is_active=True,
            )

        self.tok_super = _make_admin_jwt("super@between.indevs.in", "super_admin")
        self.tok_hm = _make_admin_jwt("hm@between.indevs.in", "hiring_manager")
        self.tok_rev = _make_admin_jwt("rev@between.indevs.in", "reviewer")
        self.tok_sup = _make_admin_jwt("sup@between.indevs.in", "support_admin")

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        RecruitmentEmailLog.objects.all().delete()
        VerificationReview.objects.all().delete()
        AdminAuditLog.objects.all().delete()
        ApplicantRoundAttempt.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        MCQQuestion.objects.all().delete()
        AdminUser.objects.all().delete()

    def _create_released_attempt(self) -> ApplicantRoundAttempt:
        att = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate,
            round=self.round_mcq,
            access_token=f"tok-{self.candidate.id}",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="submitted",
            submitted_at=timezone.now(),
            mcq_questions_served=[str(self.q1.id)],
            mcq_answers={str(self.q1.id): "A"},
            mcq_score=100.0,
            autosaved_payload={"_mcq_correct_count": 1},
        )
        mark_attempt_evaluated(str(att.id), "rev@between.indevs.in", "reviewer", "Looks good")
        att, _ = approve_result_release(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            approved_feedback="Strong problem solving.",
            include_score=True,
            reason="Approved for release",
            idempotency_key=f"rel-{att.id}",
        )
        return att

    def _admin_get(self, path, token):
        return self.factory.get(path, HTTP_AUTHORIZATION=f"Bearer {token}")

    def _admin_post(self, path, token, payload=None):
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    # ── Scenario A: Stale vs fresh `sending` ─────────────────────────────────

    def test_scenario_a_stale_sending_flagged_surfaced_and_blocks_blind_retry(self):
        att = self._create_released_attempt()

        # Fresh `sending` claim: NOT stale, NOT in failed_email_delivery, still blocks resend.
        payload = dict(att.autosaved_payload)
        meta = dict(payload["_result_release"])
        meta["email_status"] = "sending"
        meta["email_claimed_at"] = timezone.now().isoformat()
        meta["email_idempotency_key"] = "orig-key-fresh"
        payload["_result_release"] = meta
        att.autosaved_payload = payload
        att.save(update_fields=["autosaved_payload"])

        att.refresh_from_db()
        self.assertFalse(is_email_sending_stale(get_release_meta(att)))
        self.assertEqual(compute_release_state(att), "released")
        self.assertEqual(compute_queue_bucket(att), "released")
        with patch("api.services.zeptomail_backend.httpx.Client") as mock_http:
            resp_fresh = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "retry-fresh"},
                ),
                str(att.id),
            )
            mock_http.assert_not_called()
        self.assertEqual(resp_fresh.status_code, 409)
        fresh_data = json.loads(resp_fresh.content)["data"]
        self.assertEqual(fresh_data["code"], "email_in_progress")
        self.assertFalse(fresh_data["stale_sending"])

        # Backdate claim past default 10-min threshold -> stale_sending=True.
        meta["email_claimed_at"] = (timezone.now() - timedelta(minutes=12)).isoformat()
        payload["_result_release"] = meta
        att.autosaved_payload = payload
        att.save(update_fields=["autosaved_payload"])

        att.refresh_from_db()
        self.assertTrue(is_email_sending_stale(get_release_meta(att)))
        self.assertTrue(is_attempt_released_to_candidate(att))
        self.assertEqual(compute_release_state(att), "release_failed")
        self.assertEqual(compute_queue_bucket(att), "failed_email_delivery")

        summary = serialize_review_summary(att)
        self.assertTrue(summary["stale_sending"])
        self.assertEqual(summary["email_idempotency_key"], "orig-key-fresh")
        self.assertIsNotNone(summary["email_claimed_at"])

        detail = serialize_review_detail(att)
        self.assertTrue(detail["stale_sending"])
        self.assertTrue(detail["release"]["stale_sending"])

        # Appears in failed_email_delivery queue bucket.
        q_resp = admin_reviews.reviews_list(
            self._admin_get(
                "/api/v1/admin/recruitment/reviews?bucket=failed_email_delivery",
                self.tok_hm,
            )
        )
        self.assertEqual(q_resp.status_code, 200)
        q_data = json.loads(q_resp.content)["data"]
        self.assertEqual(q_data["total"], 1)
        self.assertTrue(q_data["items"][0]["stale_sending"])

        # Dynamic override_settings check: threshold=20 -> no longer stale!
        with override_settings(RESULT_EMAIL_STALE_MINUTES=20):
            self.assertFalse(is_email_sending_stale(get_release_meta(att)))
            self.assertEqual(compute_queue_bucket(att), "released")

        # Blind retry is strictly blocked with 409 + stale_sending=True + reconcile guidance.
        with patch("api.services.zeptomail_backend.httpx.Client") as mock_http:
            resp_stale = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "retry-stale"},
                ),
                str(att.id),
            )
            mock_http.assert_not_called()
        self.assertEqual(resp_stale.status_code, 409)
        stale_body = json.loads(resp_stale.content)
        self.assertEqual(stale_body["data"]["code"], "email_in_progress")
        self.assertTrue(stale_body["data"]["stale_sending"])
        self.assertIn("reconcile-email", stale_body["error"])

    # ── Scenario B: Definitively failed HTTP / ConnectError + safe retry ─────

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_scenario_b_http_reject_and_connect_error_retry_preserves_original_key(self, mock_client_cls):
        att = self._create_released_attempt()

        # 1) HTTP 500 reject -> outcome="failed", 502, email_status="failed".
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(
                500,
                {"error": {"code": "SM_500", "message": f"upstream reject {FAKE_TOKEN}"}},
            )
        )
        r_fail = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True, "idempotency_key": "orig-em-key-1"},
            ),
            str(att.id),
        )
        self.assertEqual(r_fail.status_code, 502)
        fail_data = json.loads(r_fail.content)["data"]
        self.assertEqual(fail_data["delivery_outcome"], "failed")
        self.assertEqual(fail_data["email_status"], "failed")
        self.assertEqual(fail_data["release_state"], "released")
        self.assertNotIn(FAKE_TOKEN, json.dumps(fail_data))

        att.refresh_from_db()
        self.assertTrue(is_attempt_released_to_candidate(att))
        self.assertEqual(compute_queue_bucket(att), "failed_email_delivery")

        # 2) ConnectError -> also outcome="failed" (never sent), HTTP 502.
        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ConnectError("DNS lookup failed")
        )
        r_conn = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True},
            ),
            str(att.id),
        )
        self.assertEqual(r_conn.status_code, 502)
        conn_data = json.loads(r_conn.content)["data"]
        self.assertEqual(conn_data["delivery_outcome"], "failed")
        self.assertEqual(conn_data["email_idempotency_key"], "orig-em-key-1")
        self.assertEqual(conn_data["original_email_idempotency_key"], "orig-em-key-1")

        # 3) ConnectTimeout before request sent -> outcome="failed", HTTP 502.
        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ConnectTimeout("connect timeout")
        )
        r_ct = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True, "idempotency_key": "retry-em-key-2"},
            ),
            str(att.id),
        )
        self.assertEqual(r_ct.status_code, 502)
        self.assertEqual(json.loads(r_ct.content)["data"]["delivery_outcome"], "failed")
        self.assertEqual(json.loads(r_ct.content)["data"]["original_email_idempotency_key"], "orig-em-key-1")

        # 4) Safe retry succeeds with Zoho 2xx request_id -> persists ID & preserves original key!
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(201, {"request_id": "zoho-req-ok-777"})
        )
        r_ok = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True, "idempotency_key": "retry-em-key-2"},
            ),
            str(att.id),
        )
        self.assertEqual(r_ok.status_code, 200)
        ok_data = json.loads(r_ok.content)["data"]
        self.assertEqual(ok_data["email_status"], "sent")
        self.assertEqual(ok_data["provider_request_id"], "zoho-req-ok-777")
        self.assertEqual(ok_data["email_idempotency_key"], "retry-em-key-2")
        self.assertEqual(ok_data["original_email_idempotency_key"], "orig-em-key-1")

        latest_log = RecruitmentEmailLog.objects.filter(attempt=att).order_by("-created_at").first()
        self.assertIsNotNone(latest_log)
        self.assertEqual(latest_log.status, "sent")
        self.assertEqual(latest_log.provider_request_id, "zoho-req-ok-777")

        att.refresh_from_db()
        det = serialize_review_detail(att)
        self.assertEqual(det["email_provider_request_id"], "zoho-req-ok-777")
        self.assertEqual(det["release"]["original_email_idempotency_key"], "orig-em-key-1")
        self.assertEqual(det["email_attempt_count"], 4)

    # ── Scenario C: Crash-after-accept reconciled via mark_sent ──────────────

    def test_scenario_c_reconcile_mark_sent_blocks_resend_and_validates_guards(self):
        att = self._create_released_attempt()

        # Cannot reconcile from not_sent -> 409.
        r_not_sent = admin_reviews.review_reconcile_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                self.tok_hm,
                {"resolution": "mark_sent", "reason": "Checking early"},
            ),
            str(att.id),
        )
        self.assertEqual(r_not_sent.status_code, 409)

        # Simulate crash after Zoho accepted (stuck in `sending`).
        payload = dict(att.autosaved_payload)
        meta = dict(payload["_result_release"])
        meta["email_status"] = "sending"
        meta["email_claimed_at"] = (timezone.now() - timedelta(minutes=25)).isoformat()
        payload["_result_release"] = meta
        att.autosaved_payload = payload
        att.save(update_fields=["autosaved_payload"])

        # Missing reason -> 400; invalid resolution -> 400.
        self.assertEqual(
            admin_reviews.review_reconcile_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                    self.tok_hm,
                    {"resolution": "mark_sent", "reason": "   "},
                ),
                str(att.id),
            ).status_code,
            400,
        )
        self.assertEqual(
            admin_reviews.review_reconcile_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                    self.tok_hm,
                    {"resolution": "force_resend", "reason": "Invalid choice"},
                ),
                str(att.id),
            ).status_code,
            400,
        )

        # Reconcile mark_sent with Zoho request_id -> succeeds, audited, clears stale.
        r_rec = admin_reviews.review_reconcile_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                self.tok_super,
                {
                    "resolution": "mark_sent",
                    "reason": "Confirmed delivered in Zoho CPaaS logs",
                    "provider_request_id": "zoho-reconciled-441",
                },
            ),
            str(att.id),
        )
        self.assertEqual(r_rec.status_code, 200)
        rec_data = json.loads(r_rec.content)["data"]
        self.assertEqual(rec_data["email_status"], "sent")
        self.assertFalse(rec_data["stale_sending"])
        self.assertEqual(rec_data["email_provider_request_id"], "zoho-reconciled-441")
        self.assertEqual(rec_data["release"]["email_reconciled_by"], "super@between.indevs.in")
        self.assertIsNotNone(rec_data["release"]["email_reconciled_at"])
        self.assertEqual(
            rec_data["release"]["email_reconcile_reason"],
            "Confirmed delivered in Zoho CPaaS logs",
        )

        audit = AdminAuditLog.objects.filter(
            target_id=str(att.id), action="assessment_result_email_reconciled"
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.details["resolution"], "mark_sent")
        self.assertEqual(audit.details["provider_request_id"], "zoho-reconciled-441")

        # Subsequent resend blocked with 409 email_already_sent; re-reconcile blocked 409.
        with patch("api.services.zeptomail_backend.httpx.Client") as mock_http:
            r_dup = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "after-reconcile"},
                ),
                str(att.id),
            )
            mock_http.assert_not_called()
        self.assertEqual(r_dup.status_code, 409)
        self.assertEqual(json.loads(r_dup.content)["data"]["code"], "email_already_sent")

        self.assertEqual(
            admin_reviews.review_reconcile_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                    self.tok_hm,
                    {"resolution": "mark_failed_for_retry", "reason": "Too late"},
                ),
                str(att.id),
            ).status_code,
            409,
        )

    # ── Scenario D: Timeout -> unknown_delivery -> HTTP 504 + override guard ─

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_scenario_d_timeout_unknown_delivery_blocks_blind_retry_and_requires_override(self, mock_client_cls):
        for exc_cls in (httpx.TimeoutException, httpx.ReadTimeout, httpx.WriteTimeout):
            self._clear_all()
            self.setUp()
            att = self._create_released_attempt()

            mock_client_cls.return_value = _make_mock_client(side_effect=exc_cls("socket stalled"))
            r_to = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    {"confirmed": True, "idempotency_key": "to-orig-key"},
                ),
                str(att.id),
            )
            self.assertEqual(r_to.status_code, 504, msg=f"Failed for {exc_cls.__name__}")
            to_data = json.loads(r_to.content)["data"]
            self.assertEqual(to_data["email_status"], "unknown_delivery")
            self.assertEqual(to_data["delivery_outcome"], "unknown")
            self.assertEqual(to_data["release_state"], "released")

            att.refresh_from_db()
            self.assertTrue(is_attempt_released_to_candidate(att))
            self.assertEqual(compute_release_state(att), "release_failed")
            self.assertEqual(compute_queue_bucket(att), "failed_email_delivery")

            log_row = RecruitmentEmailLog.objects.filter(attempt=att).first()
            self.assertIsNotNone(log_row)
            self.assertEqual(log_row.status, "failed")
            self.assertEqual(log_row.metadata.get("delivery_outcome"), "unknown")
            self.assertEqual(log_row.error_summary, "Delivery outcome unknown after timeout")

            self.assertTrue(
                AdminAuditLog.objects.filter(
                    target_id=str(att.id), action="assessment_result_email_unknown"
                ).exists()
            )

        # Verify blind retry & partial override flags are blocked with 409.
        mock_client_cls.reset_mock()
        for bad_payload in (
            {"confirmed": True, "idempotency_key": "blind"},
            {"confirmed": True, "confirm_possible_duplicate": True, "override_reason": ""},
            {"confirmed": True, "confirm_possible_duplicate": False, "override_reason": "Checked"},
        ):
            r_blk = admin_reviews.review_send_email(
                self._admin_post(
                    f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                    self.tok_hm,
                    bad_payload,
                ),
                str(att.id),
            )
            self.assertEqual(r_blk.status_code, 409)
            self.assertEqual(json.loads(r_blk.content)["data"]["code"], "email_delivery_unknown")
        mock_client_cls.assert_not_called()

        # Explicit override with BOTH confirm_possible_duplicate=True AND non-empty override_reason succeeds!
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(200, {"request_id": "zoho-override-99"})
        )
        r_ovr = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {
                    "confirmed": True,
                    "idempotency_key": "override-key",
                    "confirm_possible_duplicate": True,
                    "override_reason": "Confirmed bounced in Zoho support ticket #42",
                },
            ),
            str(att.id),
        )
        self.assertEqual(r_ovr.status_code, 200)
        ovr_data = json.loads(r_ovr.content)["data"]
        self.assertEqual(ovr_data["email_status"], "sent")
        self.assertEqual(ovr_data["provider_request_id"], "zoho-override-99")
        self.assertEqual(ovr_data["original_email_idempotency_key"], "to-orig-key")
        self.assertTrue(
            AdminAuditLog.objects.filter(
                target_id=str(att.id), action="assessment_result_email_duplicate_override"
            ).exists()
        )

    # ── Scenario E: mark_failed_for_retry, RBAC, secrecy & late-worker guard ─

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_scenario_e_reconcile_retry_rbac_provider_id_and_secret_redaction(self, mock_client_cls):
        att = self._create_released_attempt()

        # Put attempt into unknown_delivery via timeout.
        mock_client_cls.return_value = _make_mock_client(side_effect=httpx.ReadTimeout("timeout"))
        r_to = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True, "idempotency_key": "key-e1"},
            ),
            str(att.id),
        )
        self.assertEqual(r_to.status_code, 504)

        # RBAC: reviewer and support_admin denied (403) at both HTTP and service layer.
        r_rev = admin_reviews.review_reconcile_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                self.tok_rev,
                {"resolution": "mark_failed_for_retry", "reason": "Reviewer attempt"},
            ),
            str(att.id),
        )
        self.assertEqual(r_rev.status_code, 403)
        self.assertTrue(
            AdminAuditLog.objects.filter(
                target_id=str(att.id), action="assessment_release_reconcile_email_denied"
            ).exists()
        )

        r_sup = admin_reviews.review_reconcile_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                self.tok_sup,
                {"resolution": "mark_failed_for_retry", "reason": "Support attempt"},
            ),
            str(att.id),
        )
        self.assertEqual(r_sup.status_code, 403)

        with self.assertRaises(ResultReleaseError) as ctx_rev:
            reconcile_email_delivery(str(att.id), "rev@between.indevs.in", "reviewer", "mark_sent", "Nope")
        self.assertEqual(ctx_rev.exception.status_code, 403)
        with self.assertRaises(ResultReleaseError) as ctx_sup:
            reconcile_email_delivery(str(att.id), "sup@between.indevs.in", "support_admin", "mark_sent", "Nope")
        self.assertEqual(ctx_sup.exception.status_code, 403)

        # Reconcile as mark_failed_for_retry unlocks retry cleanly.
        r_unlock = admin_reviews.review_reconcile_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/reconcile-email",
                self.tok_hm,
                {
                    "resolution": "mark_failed_for_retry",
                    "reason": "No message record found in Zoho logs",
                },
            ),
            str(att.id),
        )
        self.assertEqual(r_unlock.status_code, 200)
        self.assertEqual(json.loads(r_unlock.content)["data"]["email_status"], "failed")

        # Retry succeeds and persists Zoho request_id.
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(200, {"request_id": "zoho-e-retry-555"})
        )
        r_retry = admin_reviews.review_send_email(
            self._admin_post(
                f"/api/v1/admin/recruitment/reviews/{att.id}/send-email",
                self.tok_hm,
                {"confirmed": True, "idempotency_key": "key-e2"},
            ),
            str(att.id),
        )
        self.assertEqual(r_retry.status_code, 200)
        self.assertEqual(json.loads(r_retry.content)["data"]["provider_request_id"], "zoho-e-retry-555")
        self.assertEqual(
            RecruitmentEmailLog.objects.filter(attempt=att).order_by("-created_at").first().provider_request_id,
            "zoho-e-retry-555",
        )

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_slow_worker_does_not_downgrade_concurrently_reconciled_sent_status(self, mock_client_cls):
        att = self._create_released_attempt()

        def _slow_timeout(*args, **kwargs):
            # Simulate admin reconciling attempt to `sent` while HTTP call is in flight.
            reconcile_email_delivery(
                str(att.id),
                "super@between.indevs.in",
                "super_admin",
                "mark_sent",
                "Verified delivered before worker timed out",
                provider_request_id="zoho-race-101",
            )
            raise httpx.ReadTimeout("late read timeout")

        mock_client_cls.return_value = _make_mock_client(side_effect=_slow_timeout)
        summary, _replayed, status = send_approved_result_email(
            str(att.id),
            "hm@between.indevs.in",
            "hiring_manager",
            confirmed=True,
            idempotency_key="race-key",
        )
        self.assertEqual(status, 200)
        self.assertEqual(summary["email_status"], "sent")
        self.assertTrue(summary.get("reconciled_concurrently"))
        att.refresh_from_db()
        self.assertEqual(get_release_meta(att)["email_status"], "sent")
        self.assertEqual(get_release_meta(att)["email_provider_request_id"], "zoho-race-101")

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_zeptomail_backend_last_results_and_email_service_delegation_zero_leakage(self, mock_client_cls):
        secret_subject = "OTP 918273 Confidential Result"
        recipient = "alice.private@example.org"
        msg = EmailMessage(
            subject=secret_subject,
            body="Secret body 918273",
            from_email="Between AI <support@between.indevs.in>",
            to=[recipient],
        )

        # 1) 2xx captures sanitized request_id; logs & results leak zero secrets/local-parts/OTP.
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(200, {"request_id": "req-safe-321"})
        )
        backend = ZohoCPaaSEmailBackend(fail_silently=False)
        with self.assertLogs("api.services.zeptomail_backend", level="INFO") as logs_ok:
            sent = backend.send_messages([msg])
        self.assertEqual(sent, 1)
        self.assertEqual(
            backend.last_results,
            [{"accepted": True, "outcome": "sent", "provider_request_id": "req-safe-321", "error": ""}],
        )
        joined_ok = "\n".join(logs_ok.output) + json.dumps(backend.last_results)
        for forbidden in (FAKE_TOKEN, "Authorization", "alice.private", "918273", secret_subject):
            self.assertNotIn(forbidden, joined_ok)

        # 2) 401 leaks zero secrets or raw email local parts in exception, logs, or last_results.
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(
                401,
                {"error": {"code": "TM_4001", "message": f"bad key Zoho-enczapikey {FAKE_TOKEN} for {recipient}"}},
            )
        )
        with self.assertLogs("api.services.zeptomail_backend", level="ERROR") as logs_err:
            with self.assertRaises(ZohoCPaaSError) as ctx_err:
                backend.send_messages([msg])
        self.assertEqual(ctx_err.exception.outcome, "failed")
        self.assertEqual(backend.last_results[0]["outcome"], "failed")
        self.assertFalse(backend.last_results[0]["accepted"])
        blob_err = "\n".join(logs_err.output) + json.dumps(backend.last_results) + str(ctx_err.exception)
        for forbidden in (FAKE_TOKEN, "alice.private", "918273", secret_subject):
            self.assertNotIn(forbidden, blob_err)

        # 3) TimeoutException sets outcome="unknown" without leaking secrets or email local part.
        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ReadTimeout(f"timeout {FAKE_TOKEN} {recipient}")
        )
        with self.assertLogs("api.services.zeptomail_backend", level="ERROR") as logs_to:
            with self.assertRaises(ZohoCPaaSError) as ctx_to:
                backend.send_messages([msg])
        self.assertEqual(ctx_to.exception.outcome, "unknown")
        self.assertEqual(backend.last_results[0]["outcome"], "unknown")
        blob_to = "\n".join(logs_to.output) + json.dumps(backend.last_results) + str(ctx_to.exception)
        for forbidden in (FAKE_TOKEN, "alice.private", "918273", secret_subject):
            self.assertNotIn(forbidden, blob_to)

        # 4) email_service.send_email() delegates cleanly to send_email_with_metadata() and handles text_body=None.
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(200, {"request_id": "meta-req-123"})
        )
        meta = email_service.send_email_with_metadata(
            to_email=recipient,
            subject=secret_subject,
            html_body="<p>Hi</p>",
            text_body=None,
        )
        self.assertEqual(
            meta,
            {
                "ok": True,
                "outcome": "sent",
                "provider": "zeptomail",
                "provider_request_id": "meta-req-123",
                "error": "",
            },
        )
        with patch(
            "api.services.email_service.send_email_with_metadata",
            return_value={"ok": False, "outcome": "unknown", "provider": "zeptomail", "provider_request_id": "", "error": "timeout"},
        ) as mock_meta:
            self.assertFalse(email_service.send_email(recipient, "Subj", "<p>Hi</p>", "Hi"))
            mock_meta.assert_called_once()
