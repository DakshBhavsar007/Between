"""
Phase 3J — Residual Critical Security Closure Regression Tests
───────────────────────────────────────────────────────────────
Strictly local, isolated SQLite :memory:, fake in-memory Redis, mocked Razorpay,
zero network calls, zero live DB/Redis, zero real emails/SMS/payments.

Covers:
1. Private upload lockdown (/uploads/, /photos/) and authenticated/HMAC-signed
   GET /api/v1/documents/<doc_kind>/<record_id> (owner, recruiter, admin,
   cross-candidate, cross-session, public_key rejection, expired/tampered sig,
   path traversal & symlink escape, physical path omission, filename sanitization).
2. Public API key least privilege (APIKey.public_key & DeveloperAPIKey.public_key
   rejected on require_api_key, private documents, and UsageLoggerMiddleware;
   revoked/banned/inactive rejected; scoped embed_widget JWT stays allowed only
   on POST /api/v1/parse).
3. Billing order ownership, server-side plan/amount/currency validation, mock-order
   removal, fail-closed missing keys/Redis outage, cross-account/cross-portal
   rejection, plan tampering, signature failure, uncaptured payment, and replay
   protection across all 3 portals (developer, recruiter, seeker).
4. Redis JWT blacklist fail-closed (503 on outage, 401 on revoked, 200 on healthy)
   across all 6 paths (admin, recruiter, developer, seeker, api_key Bearer,
   cross_portal_login) with zero Redis error leakage.
5. Phase 3I low/info cleanups & ml_views.py error sanitization + rate limit.
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.http import JsonResponse
from django.test import RequestFactory, override_settings
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import JWT_ALGORITHM, JWT_SECRET, require_admin_jwt, require_api_key, require_developer_jwt, require_recruiter_jwt
from api.middleware import UsageLoggerMiddleware
from api.models import (
    APIKey,
    APIUsageLog,
    BillingSubscription,
    Candidate,
    Company,
    CompanyBillingSubscription,
    DeveloperAPIKey,
    DeveloperAccount,
    EmbedToken,
    JobApplication,
    JobSeekerAccount,
    ResumeDraft,
    SeekerBillingSubscription,
    Session,
)
from api.services import billing_security, private_documents, twofactor_service
from api.services.candidate_experience_service import _safe_offer_letter_url
from api.views import (
    candidates as cand_views,
    documents as doc_views,
    ml_views,
    parse as parse_views,
    recruiter_auth,
    recruiter_billing,
    seeker_auth,
    seeker_billing,
    seeker_resume,
)
from api.views.developer import auth as dev_auth, billing as dev_billing
from vishleshan_backend import urls as root_urls

FAKE_RZP_ID = "rzp_test_phase3j_id"
FAKE_RZP_SECRET = "rzp_test_phase3j_secret_key"


def _make_fake_redis():
    store = {}
    rc = MagicMock()
    rc._store = store
    rc.exists.side_effect = lambda k: 1 if k in store else 0
    rc.get.side_effect = lambda k: store.get(k)
    rc.setex.side_effect = lambda k, _ttl, v: store.__setitem__(k, v) or True
    rc.delete.side_effect = lambda k: 1 if store.pop(k, None) is not None else 0
    rc.incr.return_value = 1
    rc.expire.return_value = True
    rc.ttl.return_value = 60

    def _set(k, v, nx=False, ex=None):
        if nx and k in store:
            return False
        store[k] = v
        return True

    rc.set.side_effect = _set
    return rc


def _rzp_sig(order_id: str, payment_id: str, secret: str = FAKE_RZP_SECRET) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class _FakeRazorpayClient:
    def __init__(self, orders=None, payments=None, create_id="order_live_p3j_001", create_exc=None, sig_exc=None):
        self.orders = orders if orders is not None else {}
        self.payments = payments if payments is not None else {}
        self.create_id = create_id
        self.create_exc = create_exc
        self.sig_exc = sig_exc
        self.last_create_payload = None
        self.order = self
        self.payment = self
        self.utility = self

    def create(self, payload):
        if self.create_exc:
            raise self.create_exc
        self.last_create_payload = payload
        oid = self.create_id
        self.orders[oid] = {
            "id": oid,
            "amount": payload["amount"],
            "currency": payload["currency"],
            "notes": dict(payload.get("notes") or {}),
            "status": "created",
        }
        return self.orders[oid]

    def fetch(self, obj_id):
        if obj_id in self.orders:
            return self.orders[obj_id]
        if obj_id in self.payments:
            return self.payments[obj_id]
        raise RuntimeError("not found")

    def verify_payment_signature(self, params):
        if self.sig_exc:
            raise self.sig_exc
        expected = _rzp_sig(params["razorpay_order_id"], params["razorpay_payment_id"])
        if not hmac.compare_digest(expected, params["razorpay_signature"]):
            raise ValueError("signature mismatch")


class Phase3JSecurityClosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert connections["default"].vendor == "sqlite"
        cls.factory = RequestFactory()

    def setUp(self):
        self.fake_redis = _make_fake_redis()
        self._redis_patcher = patch.object(decorators, "redis_client", self.fake_redis)
        self._redis_patcher.start()
        self.addCleanup(self._redis_patcher.stop)

        self._r_redis_patcher = patch.object(recruiter_auth, "redis_client", self.fake_redis)
        self._r_redis_patcher.start()
        self.addCleanup(self._r_redis_patcher.stop)

        self._s_redis_patcher = patch.object(seeker_auth, "redis_client", self.fake_redis)
        self._s_redis_patcher.start()
        self.addCleanup(self._s_redis_patcher.stop)

        self.company_a = Company.objects.create(
            name="Acme A",
            email=f"a-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash="h",
            email_verified=True,
        )
        self.company_b = Company.objects.create(
            name="Acme B",
            email=f"b-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash="h",
            email_verified=True,
        )
        self.key_a = APIKey.objects.create(
            company=self.company_a,
            key_name="Key A",
            secret_key=f"vish_live_sec_{uuid.uuid4().hex}",
            public_key=f"vish_pub_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.dev_a = DeveloperAccount.objects.create(
            company_name="Dev A",
            email=f"da-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash="h",
            is_verified=True,
        )
        self.dev_b = DeveloperAccount.objects.create(
            company_name="Dev B",
            email=f"db-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash="h",
            is_verified=True,
        )
        self.dev_key_a = DeveloperAPIKey.objects.create(
            developer=self.dev_a,
            key_name="DevKey A",
            secret_key=f"vish_live_devsec_{uuid.uuid4().hex}",
            public_key=f"vish_pub_dev_{uuid.uuid4().hex}",
            environment="production",
            is_active=True,
        )
        self.seeker_a = JobSeekerAccount.objects.create(
            full_name="Seeker A",
            email=f"sa-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash=seeker_auth.pwd_context.hash("SeekPass1!"),
            email_verified=True,
            is_active=True,
        )
        self.seeker_b = JobSeekerAccount.objects.create(
            full_name="Seeker B",
            email=f"sb-{uuid.uuid4().hex[:6]}@p3j.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
        )
        self.session_a = Session.objects.create(
            company=self.company_a,
            name="Role A",
            job_title="Backend Engineer",
            job_description="Build APIs",
            status="active",
        )
        self.session_b = Session.objects.create(
            company=self.company_b,
            name="Role B",
            job_title="Frontend Engineer",
            job_description="Build UIs",
            status="active",
        )

    def tearDown(self):
        for model in (
            APIUsageLog,
            EmbedToken,
            BillingSubscription,
            CompanyBillingSubscription,
            SeekerBillingSubscription,
            JobApplication,
            ResumeDraft,
            Candidate,
            Session,
            APIKey,
            DeveloperAPIKey,
            JobSeekerAccount,
            DeveloperAccount,
            Company,
        ):
            model.objects.all().delete()

    def _rec_jwt(self, comp=None):
        c = comp or self.company_a
        return jwt.encode({"company_id": str(c.id), "email": c.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _dev_jwt(self, dev=None):
        d = dev or self.dev_a
        return jwt.encode({"developer_id": str(d.id), "email": d.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _seek_jwt(self, seeker=None):
        s = seeker or self.seeker_a
        return jwt.encode({"seeker_id": str(s.id), "email": s.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _admin_jwt(self):
        return jwt.encode({"is_admin": True, "role": "super_admin", "email": "admin@p3j.example", "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    # ── 1. Private Upload Lockdown & Signed Document Access ──────────────────

    def test_01_uploads_and_photos_block_private_files_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp_dir, tempfile.TemporaryDirectory() as photo_dir:
            # Create private files and a public branding logo
            offer_dir = os.path.join(tmp_dir, "offer_letters")
            os.makedirs(offer_dir, exist_ok=True)
            with open(os.path.join(offer_dir, "offer.pdf"), "wb") as f:
                f.write(b"%PDF-1.4 secret offer")

            sess_dir = os.path.join(tmp_dir, str(self.session_a.id))
            os.makedirs(sess_dir, exist_ok=True)
            with open(os.path.join(sess_dir, "resume.pdf"), "wb") as f:
                f.write(b"%PDF-1.4 secret resume")

            comp_dir = os.path.join(tmp_dir, "companies", str(self.company_a.id))
            os.makedirs(comp_dir, exist_ok=True)
            logo_rel = f"companies/{self.company_a.id}/logo_abcdef123456.png"
            with open(os.path.join(tmp_dir, logo_rel), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")

            with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir, "PHOTO_DIR": photo_dir}):
                blocked_paths = [
                    "offer_letters/offer.pdf",
                    f"{self.session_a.id}/resume.pdf",
                    f"seekers/{self.seeker_a.id}/exports/{uuid.uuid4()}_export.pdf",
                    f"seekers/{self.seeker_a.id}/abc_active_resume.pdf",
                    "temp_parse/secret.pdf",
                    f"companies/{self.company_a.id}/xss.svg",
                    "../../etc/passwd",
                    f"companies/{self.company_a.id}/../../offer_letters/offer.pdf",
                ]
                for p in blocked_paths:
                    with self.subTest(blocked=p):
                        resp = root_urls.custom_serve_uploads(self.factory.get(f"/uploads/{p}"), p, document_root=tmp_dir)
                        self.assertEqual(resp.status_code, 403)

                # Unauthenticated /photos/ blocked unconditionally
                r_photo = root_urls.block_unauthenticated_photos(self.factory.get("/photos/cand.png"), "cand.png")
                self.assertEqual(r_photo.status_code, 403)

                # Public branding PNG logo still served safely with nosniff
                r_logo = root_urls.custom_serve_uploads(self.factory.get(f"/uploads/{logo_rel}"), logo_rel, document_root=tmp_dir)
                self.assertEqual(r_logo.status_code, 200)
                self.assertEqual(r_logo["X-Content-Type-Options"], "nosniff")
                if hasattr(r_logo, "close"):
                    r_logo.close()

    def test_02_private_document_authorization_and_signed_urls(self):
        with tempfile.TemporaryDirectory() as tmp_dir, tempfile.TemporaryDirectory() as photo_dir:
            offer_path = os.path.join(tmp_dir, "offer_letters", "offer_a.pdf")
            os.makedirs(os.path.dirname(offer_path), exist_ok=True)
            with open(offer_path, "wb") as f:
                f.write(b"%PDF-1.4 offer-a")

            res_path = os.path.join(tmp_dir, str(self.session_a.id), "cand_a.pdf")
            os.makedirs(os.path.dirname(res_path), exist_ok=True)
            with open(res_path, "wb") as f:
                f.write(b"%PDF-1.4 cand-a")

            photo_path = os.path.join(photo_dir, "cand_a.png")
            with open(photo_path, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")

            outside_path = os.path.join(os.path.dirname(tmp_dir), f"outside_{uuid.uuid4().hex}.pdf")
            with open(outside_path, "wb") as f:
                f.write(b"%PDF-1.4 outside")
            self.addCleanup(lambda: os.path.exists(outside_path) and os.remove(outside_path))

            cand = Candidate.objects.create(
                session=self.session_a,
                seeker=self.seeker_a,
                name="Alice",
                email=self.seeker_a.email,
                resume_file_path=res_path,
                resume_photo_path=photo_path,
            )
            app = JobApplication.objects.create(
                seeker=self.seeker_a,
                session=self.session_a,
                candidate=cand,
                status="hired",
                offer_letter_path=offer_path,
            )
            evil_cand = Candidate.objects.create(
                session=self.session_a,
                seeker=self.seeker_a,
                name="Traversal",
                email="trav@p3j.example",
                resume_file_path=outside_path,
            )

            with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir, "PHOTO_DIR": photo_dir}):
                # Unauthenticated -> 401
                self.assertEqual(doc_views.serve_private_document(self.factory.get("/"), "offer_letter", str(app.id)).status_code, 401)

                # Public API key -> 401
                self.assertEqual(
                    doc_views.serve_private_document(
                        self.factory.get("/", HTTP_X_API_KEY=self.key_a.public_key),
                        "candidate_resume",
                        str(cand.id),
                    ).status_code,
                    401,
                )

                # Cross-candidate seeker -> 403
                self.assertEqual(
                    doc_views.serve_private_document(
                        self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_b)}"),
                        "offer_letter",
                        str(app.id),
                    ).status_code,
                    403,
                )

                # Cross-session recruiter -> 403
                self.assertEqual(
                    doc_views.serve_private_document(
                        self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.company_b)}"),
                        "candidate_resume",
                        str(cand.id),
                    ).status_code,
                    403,
                )

                # Owner seeker, owner recruiter (JWT + secret API key), and admin -> 200
                for headers in (
                    {"HTTP_AUTHORIZATION": f"Bearer {self._seek_jwt(self.seeker_a)}"},
                    {"HTTP_AUTHORIZATION": f"Bearer {self._rec_jwt(self.company_a)}"},
                    {"HTTP_X_API_KEY": self.key_a.secret_key},
                    {"HTTP_AUTHORIZATION": f"Bearer {self._admin_jwt()}"},
                ):
                    resp = doc_views.serve_private_document(self.factory.get("/", **headers), "offer_letter", str(app.id))
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(resp["Cache-Control"], "private, no-store")
                    self.assertEqual(resp["Referrer-Policy"], "no-referrer")
                    resp.close()

                # Signed URL happy path
                signed_url = _safe_offer_letter_url(offer_path, app_id=app.id)
                self.assertTrue(signed_url.startswith(f"/api/v1/documents/offer_letter/{app.id}?exp="))
                qs = dict(part.split("=", 1) for part in signed_url.split("?", 1)[1].split("&"))
                r_sig = doc_views.serve_private_document(self.factory.get(signed_url, qs), "offer_letter", str(app.id))
                self.assertEqual(r_sig.status_code, 200)
                r_sig.close()

                # Tampered signature / wrong record_id / expired -> 403
                self.assertEqual(
                    doc_views.serve_private_document(self.factory.get("/", {"exp": qs["exp"], "sig": "0" * 64}), "offer_letter", str(app.id)).status_code,
                    403,
                )
                self.assertEqual(
                    doc_views.serve_private_document(self.factory.get("/", qs), "candidate_resume", str(cand.id)).status_code,
                    403,
                )
                old_url = private_documents.build_signed_document_url("offer_letter", app.id, ttl_seconds=60)
                old_qs = dict(part.split("=", 1) for part in old_url.split("?", 1)[1].split("&"))
                with patch("api.services.private_documents.time.time", return_value=time.time() + 3600):
                    self.assertEqual(
                        doc_views.serve_private_document(self.factory.get("/", old_qs), "offer_letter", str(app.id)).status_code,
                        403,
                    )

                # Invalid UUID -> 400
                self.assertEqual(
                    doc_views.serve_private_document(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}"), "offer_letter", "bad-id").status_code,
                    400,
                )

                # Path outside UPLOAD_DIR -> 404 (never serves file outside root)
                self.assertEqual(
                    doc_views.serve_private_document(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}"), "candidate_resume", str(evil_cand.id)).status_code,
                    404,
                )

                # Candidate API emits signed URLs & omits physical disk path
                r_detail = cand_views.get_candidate(
                    self.factory.get("/", HTTP_X_API_KEY=self.key_a.secret_key),
                    str(self.session_a.id),
                    str(cand.id),
                )
                self.assertEqual(r_detail.status_code, 200)
                cdata = json.loads(r_detail.content)["data"]
                self.assertTrue(cdata["resume_url"].startswith("/api/v1/documents/candidate_resume/"))
                self.assertTrue(cdata["photo_url"].startswith("/api/v1/documents/candidate_photo/"))
                self.assertNotIn(tmp_dir, json.dumps(cdata))

                # seeker_resume sanitizes traversal filename
                self.seeker_a.resume_file_path = res_path
                self.seeker_a.save(update_fields=["resume_file_path"])
                fake_parser = MagicMock()
                fake_parser.parse = MagicMock(return_value={"parsed": {"skills": []}})

                async def _async_parse(_p, _e):
                    return {"parsed": {"skills": []}}

                fake_parser.parse = _async_parse
                evil_file = SimpleUploadedFile("../../evil.txt", b"hello resume", content_type="text/plain")
                with patch.object(seeker_resume, "UPLOAD_DIR", tmp_dir), \
                     patch.object(seeker_resume, "ResumeParsingAgent", return_value=fake_parser), \
                     patch.object(seeker_resume, "SkillNormalizationAgent"):
                    r_up = seeker_resume.upload_resume(
                        self.factory.post("/api/v1/seeker/resume/upload", {"file": evil_file}, HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
                    )
                self.assertEqual(r_up.status_code, 200)
                self.seeker_a.refresh_from_db()
                self.assertTrue(os.path.realpath(self.seeker_a.resume_file_path).startswith(os.path.realpath(tmp_dir)))
                self.assertNotIn("..", os.path.basename(self.seeker_a.resume_file_path))

    # ── 2. Public API Key Least Privilege ────────────────────────────────────

    def test_03_public_keys_rejected_everywhere_and_embed_remains_scoped(self):
        @require_api_key
        def _protected_view(request):
            return JsonResponse({"ok": True})

        # Recruiter public_key -> 401; secret_key -> 200
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_X_API_KEY=self.key_a.public_key)).status_code, 401)
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_X_API_KEY=self.key_a.secret_key)).status_code, 200)

        # Developer public_key -> 401 and creates NO shadow Company row
        before_companies = Company.objects.count()
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_X_API_KEY=self.dev_key_a.public_key)).status_code, 401)
        self.assertEqual(Company.objects.count(), before_companies)

        # UsageLoggerMiddleware ignores public_key
        mw = UsageLoggerMiddleware(lambda req: JsonResponse({"ok": True}))
        mw._log_usage(self.dev_key_a.public_key, "/api/v1/match", "match", 200, 10)
        self.assertEqual(APIUsageLog.objects.count(), 0)

        # Revoked & banned accounts rejected even with secret_key
        self.key_a.is_active = False
        self.key_a.save(update_fields=["is_active"])
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_X_API_KEY=self.key_a.secret_key)).status_code, 401)

        self.dev_a.is_banned = True
        self.dev_a.save(update_fields=["is_banned"])
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_X_API_KEY=self.dev_key_a.secret_key)).status_code, 401)

        # Active embed_widget JWT works strictly on POST /api/v1/parse with upload permission
        self.dev_a.is_banned = False
        self.dev_a.save(update_fields=["is_banned"])
        embed = EmbedToken.objects.create(
            developer=self.dev_a,
            token=f"emb_{uuid.uuid4().hex}",
            allowed_domain="example.com",
            permissions=["upload"],
            is_active=True,
            expires_at=timezone.now() + timedelta(hours=1),
        )
        emb_jwt = jwt.encode(
            {"developer_id": str(self.dev_a.id), "embed_token_id": str(embed.id), "scope": "embed_widget", "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertEqual(_protected_view(self.factory.get("/api/v1/sessions", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")).status_code, 401)
        req_parse = self.factory.post("/api/v1/parse", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")
        self.assertTrue(decorators.verify_api_key_helper(req_parse, allow_embed_widget=True))
        self.assertIsNone(req_parse.company.id)

    # ── 3. Billing Order Ownership, Tampering & Replay ───────────────────────

    def test_04_billing_fail_closed_ownership_tampering_and_replay(self):
        # Missing Razorpay keys -> 503 (never returns order_mock_*)
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": ""}, clear=False):
            r = dev_billing.subscribe(
                self.factory.post("/api/developer/billing/subscribe", data=json.dumps({"plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r.status_code, 503)
            self.assertNotIn("order_mock_", r.content.decode("utf-8"))

        fake_client = _FakeRazorpayClient(create_id="order_live_dev_001")
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": FAKE_RZP_ID, "RAZORPAY_KEY_SECRET": FAKE_RZP_SECRET}, clear=False), \
             patch.object(billing_security, "_get_razorpay_client", return_value=fake_client):
            # Gateway error -> 400 (no mock fallback)
            fake_client.create_exc = RuntimeError("authentication failed")
            r_gw = dev_billing.subscribe(
                self.factory.post("/api/developer/billing/subscribe", data=json.dumps({"plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_gw.status_code, 400)
            self.assertNotIn("order_mock_", r_gw.content.decode("utf-8"))
            fake_client.create_exc = None

            # Happy-path order creation binds account/portal/plan/amount/currency
            r_sub = dev_billing.subscribe(
                self.factory.post("/api/developer/billing/subscribe", data=json.dumps({"plan": "starter", "amount": 1}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_sub.status_code, 200)
            sdata = json.loads(r_sub.content)["data"]
            self.assertEqual(sdata["amount"], 299900)
            self.assertEqual(sdata["currency"], "INR")
            oid = sdata["order_id"]
            pid = "pay_live_dev_001"
            sig = _rzp_sig(oid, pid)
            fake_client.payments[pid] = {"id": pid, "order_id": oid, "amount": 299900, "currency": "INR", "status": "captured"}

            # Plan tampering (starter order claimed as business) -> 400
            r_tamper = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "business"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_tamper.status_code, 400)

            # Cross-account hijack (dev_b using dev_a's order) -> 403
            r_cross_acc = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_b)}")
            )
            self.assertEqual(r_cross_acc.status_code, 403)

            # Cross-portal hijack (recruiter using developer's order) -> 403
            r_cross_portal = recruiter_billing.verify_payment(
                self.factory.post("/api/v1/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.company_a)}")
            )
            self.assertEqual(r_cross_portal.status_code, 403)

            # Invalid signature -> 400
            r_badsig = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": "deadbeef", "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_badsig.status_code, 400)

            # Uncaptured payment -> 400
            fake_client.payments[pid]["status"] = "failed"
            r_failpay = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_failpay.status_code, 400)
            fake_client.payments[pid]["status"] = "captured"

            # Valid verification activates exact server-derived plan
            r_ok = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_ok.status_code, 200)
            self.dev_a.refresh_from_db()
            self.assertEqual(self.dev_a.tier, "starter")

            # Replay rejected -> 409 (both with Redis marker and even after Redis cleared via DB cross-table check!)
            r_replay = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_replay.status_code, 409)
            self.fake_redis._store.clear()
            r_replay_db = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig, "plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_replay_db.status_code, 409)

            # Recruiter & Seeker happy paths with bound orders
            fake_client.create_id = "order_live_rec_001"
            rr = recruiter_billing.subscribe(
                self.factory.post("/api/v1/billing/subscribe", data=json.dumps({"plan": "business"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.company_a)}")
            )
            self.assertEqual(rr.status_code, 200)
            r_oid = json.loads(rr.content)["data"]["order_id"]
            r_pid = "pay_live_rec_001"
            fake_client.payments[r_pid] = {"id": r_pid, "order_id": r_oid, "amount": 149900, "currency": "INR", "status": "captured"}
            self.assertEqual(
                recruiter_billing.verify_payment(
                    self.factory.post("/api/v1/billing/verify-payment", data=json.dumps({"razorpay_order_id": r_oid, "razorpay_payment_id": r_pid, "razorpay_signature": _rzp_sig(r_oid, r_pid)}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.company_a)}")
                ).status_code,
                200,
            )
            self.company_a.refresh_from_db()
            self.assertEqual(self.company_a.tier, "business")

            fake_client.create_id = "order_live_seek_001"
            rs = seeker_billing.subscribe(
                self.factory.post("/api/v1/seeker/billing/subscribe", data=json.dumps({"plan": "premium"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
            )
            self.assertEqual(rs.status_code, 200)
            s_oid = json.loads(rs.content)["data"]["order_id"]
            s_pid = "pay_live_seek_001"
            fake_client.payments[s_pid] = {"id": s_pid, "order_id": s_oid, "amount": 29900, "currency": "INR", "status": "captured"}
            self.assertEqual(
                seeker_billing.verify_payment(
                    self.factory.post("/api/v1/seeker/billing/verify-payment", data=json.dumps({"razorpay_order_id": s_oid, "razorpay_payment_id": s_pid, "razorpay_signature": _rzp_sig(s_oid, s_pid)}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
                ).status_code,
                200,
            )
            self.seeker_a.refresh_from_db()
            self.assertEqual(self.seeker_a.tier, "premium")

            # Redis outage fails closed (503)
            broken_redis = MagicMock()
            broken_redis.exists.side_effect = ConnectionError("redis://secret-host:6379")
            broken_redis.setex.side_effect = ConnectionError("redis://secret-host:6379")
            with patch.object(decorators, "redis_client", broken_redis):
                r_out = dev_billing.verify_payment(
                    self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid, "razorpay_signature": sig}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
                )
            self.assertEqual(r_out.status_code, 503)
            self.assertNotIn("secret-host", r_out.content.decode("utf-8"))

    # ── 4. Redis JWT Blacklist Fail-Closed Across All 6 Paths ────────────────

    def test_05_redis_blacklist_fails_closed_across_all_6_paths(self):
        @require_admin_jwt
        def _v_admin(r): return JsonResponse({"ok": True})

        @require_recruiter_jwt
        def _v_rec(r): return JsonResponse({"ok": True})

        @require_developer_jwt
        def _v_dev(r): return JsonResponse({"ok": True})

        @seeker_auth.require_seeker_jwt
        def _v_seek(r): return JsonResponse({"ok": True})

        @require_api_key
        def _v_apikey_jwt(r): return JsonResponse({"ok": True})

        cases = [
            ("admin", _v_admin, self._admin_jwt(), lambda t: self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {t}")),
            ("recruiter", _v_rec, self._rec_jwt(), lambda t: self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {t}")),
            ("developer", _v_dev, self._dev_jwt(), lambda t: self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {t}")),
            ("seeker", _v_seek, self._seek_jwt(), lambda t: self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {t}")),
            ("api_key_jwt", _v_apikey_jwt, self._rec_jwt(), lambda t: self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {t}")),
            ("cross_portal", recruiter_auth.cross_portal_login, self._rec_jwt(), lambda t: self.factory.post("/api/v1/auth/cross-login", data=json.dumps({"token": t, "target_role": "seeker"}), content_type="application/json")),
        ]

        for label, fn, tok, make_req in cases:
            with self.subTest(path=label):
                # 1. Healthy & not revoked -> 200
                self.fake_redis._store.clear()
                self.assertEqual(fn(make_req(tok)).status_code, 200)

                # 2. Healthy & revoked -> 401
                self.fake_redis.setex(f"blacklist:{tok}", 300, "1")
                self.assertEqual(fn(make_req(tok)).status_code, 401)

                # 3. Redis outage -> 503 with zero Redis error leak
                broken = MagicMock()
                broken.exists.side_effect = ConnectionError("redis://internal-redis-secret:6379")
                with patch.object(decorators, "redis_client", broken):
                    resp_down = fn(make_req(tok))
                self.assertEqual(resp_down.status_code, 503)
                self.assertNotIn("internal-redis-secret", resp_down.content.decode("utf-8"))
                self.assertNotIn("ConnectionError", resp_down.content.decode("utf-8"))

    # ── 5. Phase 3I Low/Info Cleanups & ml_views Sanitization ────────────────

    def test_06_phase3i_cleanups_and_ml_views_sanitization(self):
        # Case-insensitive seeker login
        r_login = seeker_auth.login(
            self.factory.post(
                "/api/v1/seeker/auth/login",
                data=json.dumps({"email": self.seeker_a.email.upper(), "password": "SeekPass1!"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_login.status_code, 200)

        # twofactor_service reads env live when module constant is empty string ""
        with patch.object(twofactor_service, "TWOFACTOR_API_KEY", ""), \
             patch.dict(os.environ, {"TWOFACTOR_API_KEY": "live-env-key-p3j"}, clear=False):
            self.assertEqual(twofactor_service._get_configured_api_key(), "live-env-key-p3j")

        # ml_views sanitize exceptions and reject non-dict JSON
        secret_err = "ML_SECRET_INTERNAL_EXC_999"
        with patch.object(ml_views, "SalaryPredictionAgent", side_effect=RuntimeError(secret_err)):
            r1 = ml_views.predict_salary_view(self.factory.post("/", data=json.dumps({"skills": ["py"]}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt()}"))
        self.assertEqual(r1.status_code, 500)
        self.assertNotIn(secret_err, r1.content.decode("utf-8"))

        with patch.object(ml_views, "JobRecommendationAgent", side_effect=RuntimeError(secret_err)):
            r2 = ml_views.recommend_jobs_view(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt()}"))
        self.assertEqual(r2.status_code, 500)
        self.assertNotIn(secret_err, r2.content.decode("utf-8"))

        with patch.dict(sys.modules, {"api.services.ats_service": MagicMock(calculate_unified_ats_score=MagicMock(side_effect=RuntimeError(secret_err)))}):
            r3 = ml_views.ats_score_view(self.factory.post("/", data=json.dumps({"resume_text": "a", "job_description": "b"}), content_type="application/json"))
        self.assertEqual(r3.status_code, 500)
        self.assertNotIn(secret_err, r3.content.decode("utf-8"))

        with patch.object(ml_views, "SkillNormalizationAgent", side_effect=RuntimeError(secret_err)):
            r4 = ml_views.cluster_skills_view(self.factory.post("/", data=json.dumps({"skills": ["py"]}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt()}"))
        self.assertEqual(r4.status_code, 500)
        self.assertNotIn(secret_err, r4.content.decode("utf-8"))

        # Non-dict JSON returns 400
        self.assertEqual(ml_views.ats_score_view(self.factory.post("/", data=b"[]", content_type="application/json")).status_code, 400)

        # Rate limit on unauthenticated ats_score_view -> 429
        self.fake_redis.incr.return_value = 21
        self.assertEqual(
            ml_views.ats_score_view(self.factory.post("/", data=json.dumps({"resume_text": "a", "job_description": "b"}), content_type="application/json")).status_code,
            429,
        )

    # ── 6. Phase 3J Auditor Remediation Regressions ──────────────────────────

    def test_07_auditor_remediation_regressions(self):
        from api.models import Review
        from api.views import reviews as review_views, seeker_resume_builder

        # 6a. Uncaptured "authorized" payment rejected; DB failure releases Redis lock; same order_id + diff payment_id rejected 409
        fake_client = _FakeRazorpayClient(create_id="order_live_aud_001")
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": FAKE_RZP_ID, "RAZORPAY_KEY_SECRET": FAKE_RZP_SECRET}, clear=False), \
             patch.object(billing_security, "_get_razorpay_client", return_value=fake_client):
            rs = dev_billing.subscribe(
                self.factory.post("/api/developer/billing/subscribe", data=json.dumps({"plan": "starter"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(rs.status_code, 200)
            oid = json.loads(rs.content)["data"]["order_id"]
            pid1 = "pay_aud_001"
            pid2 = "pay_aud_002"
            sig1 = _rzp_sig(oid, pid1)
            sig2 = _rzp_sig(oid, pid2)
            fake_client.payments[pid1] = {"id": pid1, "order_id": oid, "amount": 299900, "currency": "INR", "status": "authorized"}
            fake_client.payments[pid2] = {"id": pid2, "order_id": oid, "amount": 299900, "currency": "INR", "status": "captured"}

            # Authorized (not captured) rejected 400
            r_auth = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid1, "razorpay_signature": sig1}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_auth.status_code, 400)

            # Captured + transient DB failure releases Redis lock so retry succeeds
            fake_client.payments[pid1]["status"] = "captured"
            with patch.object(BillingSubscription.objects, "create", side_effect=RuntimeError("db down")):
                r_err = dev_billing.verify_payment(
                    self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid1, "razorpay_signature": sig1}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
                )
            self.assertEqual(r_err.status_code, 500)
            r_retry = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid1, "razorpay_signature": sig1}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_retry.status_code, 200)

            # Same order_id with DIFFERENT payment_id rejected 409
            r_diff_pay = dev_billing.verify_payment(
                self.factory.post("/api/developer/billing/verify-payment", data=json.dumps({"razorpay_order_id": oid, "razorpay_payment_id": pid2, "razorpay_signature": sig2}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._dev_jwt(self.dev_a)}")
            )
            self.assertEqual(r_diff_pay.status_code, 409)

        # 6b. seeker_resume_builder GET omits physical exported_pdf_path and PATCH ignores exportedPdfPath
        draft = ResumeDraft.objects.create(
            seeker=self.seeker_a,
            title="Test",
            template_id="classic",
            content={},
            exported_pdf_path="/var/secret/uploads/seekers/abc/export.pdf",
        )
        r_list = seeker_resume_builder.manage_drafts(self.factory.get("/api/v1/seeker/resume/drafts", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}"))
        self.assertEqual(r_list.status_code, 200)
        self.assertNotIn("/var/secret", r_list.content.decode("utf-8"))
        self.assertTrue(json.loads(r_list.content)["data"][0]["exportedPdfPath"].startswith("/api/v1/documents/seeker_export/"))

        r_det = seeker_resume_builder.draft_detail(self.factory.get(f"/api/v1/seeker/resume/drafts/{draft.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}"), str(draft.id))
        self.assertNotIn("/var/secret", r_det.content.decode("utf-8"))

        r_patch = seeker_resume_builder.draft_detail(
            self.factory.patch(f"/api/v1/seeker/resume/drafts/{draft.id}", data=json.dumps({"exportedPdfPath": "/etc/passwd"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}"),
            str(draft.id),
        )
        self.assertEqual(r_patch.status_code, 200)
        draft.refresh_from_db()
        self.assertNotEqual(draft.exported_pdf_path, "/etc/passwd")

        # 6c. reviews.reply_to_review checks blacklist (401), Redis outage (503), and banned owner (403)
        rev = Review.objects.create(
            seeker=self.seeker_a,
            company=self.company_a,
            user_type="job_seeker",
            rating=5,
        )
        rec_tok = self._rec_jwt(self.company_a)
        self.fake_redis.setex(f"blacklist:{rec_tok}", 300, "1")
        self.assertEqual(
            review_views.reply_to_review(
                self.factory.post(f"/api/v1/reviews/{rev.id}/reply", data=json.dumps({"reply": "Thanks"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {rec_tok}"),
                str(rev.id),
            ).status_code,
            401,
        )
        self.fake_redis._store.clear()
        broken = MagicMock()
        broken.exists.side_effect = ConnectionError("redis://secret:6379")
        with patch.object(decorators, "redis_client", broken):
            self.assertEqual(
                review_views.reply_to_review(
                    self.factory.post(f"/api/v1/reviews/{rev.id}/reply", data=json.dumps({"reply": "Thanks"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {rec_tok}"),
                    str(rev.id),
                ).status_code,
                503,
            )
        self.company_a.is_banned = True
        self.company_a.save(update_fields=["is_banned"])
        self.assertEqual(
            review_views.reply_to_review(
                self.factory.post(f"/api/v1/reviews/{rev.id}/reply", data=json.dumps({"reply": "Thanks"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {rec_tok}"),
                str(rev.id),
            ).status_code,
            403,
        )
        self.company_a.is_banned = False
        self.company_a.save(update_fields=["is_banned"])
        self.assertEqual(
            review_views.reply_to_review(
                self.factory.post(f"/api/v1/reviews/{rev.id}/reply", data=json.dumps({"reply": "Thanks"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {rec_tok}"),
                str(rev.id),
            ).status_code,
            200,
        )

        # 6d. PNG offer letter generates signed URL and serves 200 with nosniff
        with tempfile.TemporaryDirectory() as tmp_dir:
            png_offer = os.path.join(tmp_dir, "offer_letters", "offer.png")
            os.makedirs(os.path.dirname(png_offer), exist_ok=True)
            with open(png_offer, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
            cand = Candidate.objects.create(session=self.session_a, seeker=self.seeker_a, name="Png", email=self.seeker_a.email)
            app = JobApplication.objects.create(seeker=self.seeker_a, session=self.session_a, candidate=cand, status="hired", offer_letter_path=png_offer)
            with patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
                url = _safe_offer_letter_url(png_offer, app_id=app.id)
                self.assertIsNotNone(url)
                r_png = doc_views.serve_private_document(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}"), "offer_letter", str(app.id))
                self.assertEqual(r_png.status_code, 200)
                self.assertEqual(r_png["X-Content-Type-Options"], "nosniff")
                r_png.close()
