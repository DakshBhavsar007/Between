"""
Phase 3J.1 — Low Findings Closure & Full Django URL/Middleware Integration Tests
───────────────────────────────────────────────────────────────────────────────
Runs strictly locally on SQLite :memory: with fake Redis, zero live DB/Redis,
zero real network calls, zero emails/SMS.

Covers:
1. check_rate_limit Redis failure handling:
   - INCR failure -> 503 (sanitized, zero Redis details leaked)
   - EXPIRE failure (used == 1) -> 503, cleanup DELETE attempted, DELETE error
     does not mask 503
   - DECR failure (used > limit) -> still returns 429 (does not mask limit with 500)
   - Unauthenticated check_rate_limit with blacklist outage -> 503
   - R4 quota warning log omits raw exception strings
2. Public /uploads/ base64 fallback & magic-byte validation:
   - Rejects invalid UUID, short/dummy filename, mismatched entity/prefix
   - Rejects malformed base64, oversized (>2 MiB) base64, MIME/magic mismatch,
     SVG/HTML/GIF disguised as .png
   - Disk branding file with HTML/fake bytes renamed .png -> 403
   - Upload endpoints reject fake non-image bytes claiming .png -> 400
   - Valid PNG, JPEG, WEBP magic bytes & base64 data URIs succeed with nosniff
3. reviews.py _extract_user_identity & public review read consistency:
   - Valid JWT -> identity extracted (`is_own: True`)
   - Revoked (blacklisted) JWT -> ignored (`200`, `is_own: False`)
   - Redis outage -> token untrusted (`200`, `is_own: False`)
   - Expired / malformed / embed_widget / purpose JWT -> ignored cleanly (`200`)
4. Full Django Client() URL-resolver + real middleware integration tests:
   - /api/v1/documents/<doc_kind>/<record_id> (anonymous 401, public_key 401,
     owner seeker 200, owner recruiter 200, secret key 200, admin 200,
     cross-account 403, cross-session 403, valid signed URL 200, expired 403,
     tampered sig 403, missing file 404, invalid UUID 400, revoked JWT 401,
     Redis outage 503, OS symlink escape 404/403 when OS permits symlink creation)
   - /uploads/ and /photos/ block all private documents, traversal, and SVG via
     real Django URL routing & middleware
"""

import base64
import json
import os
import tempfile
import time
import unittest
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.http import JsonResponse
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import JWT_ALGORITHM, JWT_SECRET, check_rate_limit
from api.models import (
    APIKey,
    Candidate,
    Company,
    DeveloperAccount,
    DeveloperAPIKey,
    JobApplication,
    JobSeekerAccount,
    ResumeDraft,
    Review,
    Session,
)
from api.services import private_documents
from api.views import recruiter_auth, reviews as review_views, seeker_auth
from api.views.developer import auth as dev_auth

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 24
GIF_BYTES = b"GIF89a" + b"\x00" * 32
SVG_BYTES = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"


def _data_uri(mime: str, raw: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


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
    rc.decr.return_value = 0
    rc.ttl.return_value = 60
    return rc


@override_settings(ROOT_URLCONF="vishleshan_backend.urls", ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"], SECURE_SSL_REDIRECT=False)
class Phase3J1IntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert connections["default"].vendor == "sqlite"
        cls.factory = RequestFactory()
        cls.client = Client()

    def setUp(self):
        self.fake_redis = _make_fake_redis()
        self._r1 = patch.object(decorators, "redis_client", self.fake_redis)
        self._r2 = patch.object(recruiter_auth, "redis_client", self.fake_redis)
        self._r3 = patch.object(seeker_auth, "redis_client", self.fake_redis)
        for p in (self._r1, self._r2, self._r3):
            p.start()
            self.addCleanup(p.stop)

        self.comp_a = Company.objects.create(
            name="P3J1 Co A",
            email=f"ca-{uuid.uuid4().hex[:6]}@p3j1.example",
            password_hash="h",
            email_verified=True,
            tier="free",
        )
        self.comp_b = Company.objects.create(
            name="P3J1 Co B",
            email=f"cb-{uuid.uuid4().hex[:6]}@p3j1.example",
            password_hash="h",
            email_verified=True,
            tier="free",
        )
        self.key_a = APIKey.objects.create(
            company=self.comp_a,
            key_name="KA",
            secret_key=f"vish_live_p3j1_{uuid.uuid4().hex}",
            public_key=f"vish_pub_p3j1_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.dev_a = DeveloperAccount.objects.create(
            company_name="P3J1 Dev",
            email=f"da-{uuid.uuid4().hex[:6]}@p3j1.example",
            password_hash="h",
            is_verified=True,
        )
        self.seeker_a = JobSeekerAccount.objects.create(
            full_name="Seeker A",
            email=f"sa-{uuid.uuid4().hex[:6]}@p3j1.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
        )
        self.seeker_b = JobSeekerAccount.objects.create(
            full_name="Seeker B",
            email=f"sb-{uuid.uuid4().hex[:6]}@p3j1.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
        )
        self.session_a = Session.objects.create(
            company=self.comp_a,
            name="Sess A",
            job_title="Engineer",
            job_description="Build things",
            status="active",
        )

    def tearDown(self):
        for m in (
            Review,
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
            m.objects.all().delete()

    def _rec_jwt(self, comp=None, exp_delta=timedelta(hours=1)):
        c = comp or self.comp_a
        return jwt.encode({"company_id": str(c.id), "email": c.email, "exp": timezone.now() + exp_delta}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _seek_jwt(self, seeker=None, exp_delta=timedelta(hours=1)):
        s = seeker or self.seeker_a
        return jwt.encode({"seeker_id": str(s.id), "email": s.email, "exp": timezone.now() + exp_delta}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _dev_jwt(self, dev=None):
        d = dev or self.dev_a
        return jwt.encode({"developer_id": str(d.id), "email": d.email, "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    def _admin_jwt(self):
        return jwt.encode({"is_admin": True, "role": "super_admin", "email": "admin@p3j1.example", "exp": timezone.now() + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALGORITHM)

    # ── 1. check_rate_limit Redis failure handling ───────────────────────────

    def test_01_check_rate_limit_redis_failures(self):
        @check_rate_limit("parse")
        def _dummy(request):
            return JsonResponse({"ok": True})

        def _req():
            r = self.factory.post("/api/v1/parse")
            self.comp_a._api_key_obj = self.key_a
            r.company = self.comp_a
            return r

        # INCR failure -> fail closed 503 without leaking Redis error
        self.fake_redis.incr.side_effect = ConnectionError("redis://rl-secret-host:6379")
        resp_incr = _dummy(_req())
        self.assertEqual(resp_incr.status_code, 503)
        self.assertNotIn("rl-secret-host", resp_incr.content.decode("utf-8"))
        self.assertNotIn("ConnectionError", resp_incr.content.decode("utf-8"))

        # EXPIRE failure on used == 1 -> 503, cleanup DELETE called, cleanup error does NOT mask 503
        self.fake_redis.incr.side_effect = None
        self.fake_redis.incr.return_value = 1
        self.fake_redis.expire.side_effect = RuntimeError("expire-secret-err")
        self.fake_redis.delete.side_effect = RuntimeError("delete-secret-err")
        resp_exp = _dummy(_req())
        self.assertEqual(resp_exp.status_code, 503)
        self.fake_redis.delete.assert_called_once()
        body_exp = resp_exp.content.decode("utf-8")
        self.assertNotIn("expire-secret-err", body_exp)
        self.assertNotIn("delete-secret-err", body_exp)

        # DECR failure when used > action_limit -> still returns 429 with capped used count
        self.fake_redis.expire.side_effect = None
        self.fake_redis.delete.side_effect = None
        self.fake_redis.incr.return_value = 105  # free parse limit is 100
        self.fake_redis.decr.side_effect = ConnectionError("decr-secret-err")
        resp_decr = _dummy(_req())
        self.assertEqual(resp_decr.status_code, 429)
        decr_json = json.loads(resp_decr.content)
        self.assertEqual(decr_json["data"]["used"], 100)
        self.assertNotIn("decr-secret-err", resp_decr.content.decode("utf-8"))

        # EXPIRE TTL is always >= 1 even at last microsecond of the month
        self.fake_redis.decr.side_effect = None
        self.fake_redis.expire.reset_mock()
        self.fake_redis.incr.return_value = 1
        fake_dt = MagicMock(wraps=decorators.datetime)
        fake_dt.now.return_value = decorators.datetime(2026, 12, 31, 23, 59, 59, 999999)
        with patch.object(decorators, "datetime", fake_dt):
            resp_ttl = _dummy(_req())
        self.assertEqual(resp_ttl.status_code, 200)
        self.assertGreaterEqual(self.fake_redis.expire.call_args[0][1], 1)

        # R4 80% quota warning email failure logs only exception type (no raw error leak)
        self.fake_redis.incr.return_value = 80
        with patch("api.services.email_service.send_parse_quota_warning_to_recruiter", side_effect=RuntimeError("smtp-secret-token-xyz")), \
             self.assertLogs("api.decorators", level="WARNING") as cm:
            resp_r4 = _dummy(_req())
        self.assertEqual(resp_r4.status_code, 200)
        joined_logs = "\n".join(cm.output)
        self.assertIn("RuntimeError", joined_logs)
        self.assertNotIn("smtp-secret-token-xyz", joined_logs)

        # Unauthenticated check_rate_limit with blacklist outage -> 503
        self.fake_redis.exists.side_effect = ConnectionError("bl-secret-host:6379")
        r_unauth = self.factory.post("/api/v1/parse", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt()}")
        resp_bl = _dummy(r_unauth)
        self.assertEqual(resp_bl.status_code, 503)
        self.assertNotIn("bl-secret-host", resp_bl.content.decode("utf-8"))

    # ── 2. Base64 fallback & magic-byte validation ───────────────────────────

    def test_02_base64_and_branding_image_magic_byte_validation(self):
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            hex32 = "a" * 32

            # Valid PNG, JPEG, WEBP base64 DB fallbacks succeed with nosniff + Cache-Control
            self.comp_a.logo_path = _data_uri("image/png", PNG_BYTES)
            self.comp_a.save(update_fields=["logo_path"])
            r_png = self.client.get(f"/uploads/companies/{self.comp_a.id}/logo_{hex32}.png")
            self.assertEqual(r_png.status_code, 200)
            self.assertEqual(r_png["Content-Type"], "image/png")
            self.assertEqual(r_png["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r_png["Cache-Control"], "public, max-age=300")
            self.assertEqual(r_png.content, PNG_BYTES)

            self.seeker_a.avatar_path = _data_uri("image/jpeg", JPEG_BYTES)
            self.seeker_a.save(update_fields=["avatar_path"])
            r_jpg = self.client.get(f"/uploads/seekers/{self.seeker_a.id}/avatar_{hex32}.jpg")
            self.assertEqual(r_jpg.status_code, 200)
            self.assertEqual(r_jpg["Content-Type"], "image/jpeg")
            self.assertEqual(r_jpg["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r_jpg["Cache-Control"], "public, max-age=300")
            self.assertEqual(r_jpg.content, JPEG_BYTES)

            self.dev_a.avatar_path = _data_uri("image/webp", WEBP_BYTES)
            self.dev_a.save(update_fields=["avatar_path"])
            r_webp = self.client.get(f"/uploads/developers/{self.dev_a.id}/avatar_{hex32}.webp")
            self.assertEqual(r_webp.status_code, 200)
            self.assertEqual(r_webp["Content-Type"], "image/webp")
            self.assertEqual(r_webp["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r_webp["Cache-Control"], "public, max-age=300")
            self.assertEqual(r_webp.content, WEBP_BYTES)

            # Dummy short filename & mismatched entity/prefix -> 403
            self.assertEqual(self.client.get(f"/uploads/seekers/{self.seeker_a.id}/avatar_0.png").status_code, 403)
            self.assertEqual(self.client.get(f"/uploads/companies/{self.comp_a.id}/avatar_{hex32}.png").status_code, 403)
            self.assertEqual(self.client.get(f"/uploads/seekers/not-a-uuid/avatar_{hex32}.png").status_code, 403)

            # Invalid base64, SVG/HTML/GIF disguised as PNG, MIME/magic mismatch, and oversized (>2 MiB)
            for bad_uri in (
                "data:image/png;base64,!!!not-base64!!!",
                _data_uri("image/png", b"<script>alert(1)</script>"),
                _data_uri("image/png", SVG_BYTES),
                _data_uri("image/png", GIF_BYTES),
                _data_uri("image/gif", GIF_BYTES),
                _data_uri("image/svg+xml", SVG_BYTES),
                _data_uri("image/png", JPEG_BYTES),
                _data_uri("image/png", PNG_BYTES + b"\x00" * (private_documents.MAX_BRANDING_IMAGE_BYTES + 16)),
            ):
                self.assertIsNone(private_documents.decode_and_validate_base64_image(bad_uri))
                self.comp_a.logo_path = bad_uri
                self.comp_a.save(update_fields=["logo_path"])
                resp = self.client.get(f"/uploads/companies/{self.comp_a.id}/logo_{hex32}.png")
                self.assertEqual(resp["Content-Type"], "image/svg+xml")  # safe static placeholder only
                self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
                self.assertNotIn(b"<script>", resp.content)

            # Disk branding files: valid PNG succeeds with headers; HTML-as-PNG & >2 MiB -> 403
            comp_dir = os.path.join(tmp_dir, "companies", str(self.comp_a.id))
            os.makedirs(comp_dir, exist_ok=True)
            valid_name = f"logo_{'c' * 32}.png"
            with open(os.path.join(comp_dir, valid_name), "wb") as f:
                f.write(PNG_BYTES)
            r_valid_disk = self.client.get(f"/uploads/companies/{self.comp_a.id}/{valid_name}")
            self.assertEqual(r_valid_disk.status_code, 200)
            self.assertEqual(r_valid_disk["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r_valid_disk["Cache-Control"], "public, max-age=300")
            self.assertEqual(b"".join(r_valid_disk.streaming_content), PNG_BYTES)
            r_valid_disk.close()

            big_name = f"logo_{'d' * 32}.png"
            with open(os.path.join(comp_dir, big_name), "wb") as f:
                f.write(PNG_BYTES + b"\x00" * (private_documents.MAX_BRANDING_IMAGE_BYTES + 1))
            self.assertEqual(self.client.get(f"/uploads/companies/{self.comp_a.id}/{big_name}").status_code, 403)

            fake_name = f"logo_{'b' * 32}.png"
            with open(os.path.join(comp_dir, fake_name), "wb") as f:
                f.write(b"<html><body>xss</body></html>")
            r_fake_disk = self.client.get(f"/uploads/companies/{self.comp_a.id}/{fake_name}")
            self.assertEqual(r_fake_disk.status_code, 403)

            # Intra-root symlink to another PNG in UPLOAD_DIR -> blocked (403) when OS permits symlinks
            intra_target = os.path.join(tmp_dir, "offer_letters", "internal_logo.png")
            os.makedirs(os.path.dirname(intra_target), exist_ok=True)
            with open(intra_target, "wb") as f:
                f.write(PNG_BYTES)
            intra_link = os.path.join(comp_dir, f"logo_{'e' * 32}.png")
            try:
                os.symlink(intra_target, intra_link)
                self.assertEqual(self.client.get(f"/uploads/companies/{self.comp_a.id}/logo_{'e' * 32}.png").status_code, 403)
            except (OSError, NotImplementedError):
                pass

            # Upload endpoints: reject fake/SVG/GIF bytes as .png (400), reject >2 MiB (400), accept valid PNG (200)
            oversized_png = PNG_BYTES + b"\x00" * (private_documents.MAX_BRANDING_IMAGE_BYTES + 1)
            for handler, jwt_tok in (
                (recruiter_auth.upload_logo, self._rec_jwt()),
                (seeker_auth.upload_avatar, self._seek_jwt()),
                (dev_auth.upload_avatar, self._dev_jwt()),
            ):
                for bad_bytes in (b"<html>not png</html>", SVG_BYTES, GIF_BYTES):
                    up = SimpleUploadedFile("x.png", bad_bytes, content_type="image/png")
                    self.assertEqual(
                        handler(self.factory.post("/", {"file": up}, HTTP_AUTHORIZATION=f"Bearer {jwt_tok}")).status_code,
                        400,
                    )
                big_up = SimpleUploadedFile("big.png", oversized_png, content_type="image/png")
                r_big = handler(self.factory.post("/", {"file": big_up}, HTTP_AUTHORIZATION=f"Bearer {jwt_tok}"))
                self.assertEqual(r_big.status_code, 400)
                self.assertIn("2 MB", r_big.content.decode("utf-8"))
                good_up = SimpleUploadedFile("ok.png", PNG_BYTES, content_type="image/png")
                self.assertEqual(
                    handler(self.factory.post("/", {"file": good_up}, HTTP_AUTHORIZATION=f"Bearer {jwt_tok}")).status_code,
                    200,
                )

    # ── 3. reviews.py _extract_user_identity revocation consistency ──────────

    def test_03_reviews_extract_user_identity_revocation_consistency(self):
        cache.clear()
        rev = Review.objects.create(seeker=self.seeker_a, company=self.comp_a, user_type="job_seeker", rating=5)
        valid_tok = self._seek_jwt(self.seeker_a)
        rec_tok = self._rec_jwt(self.comp_a)
        dev_tok = self._dev_jwt(self.dev_a)
        expired_tok = self._seek_jwt(self.seeker_a, exp_delta=timedelta(minutes=-5))
        embed_tok = jwt.encode(
            {"developer_id": str(self.dev_a.id), "scope": "embed_widget", "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        reset_tok = jwt.encode(
            {"seeker_id": str(self.seeker_a.id), "purpose": "password_reset", "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        launch_tok = jwt.encode(
            {"seeker_id": str(self.seeker_a.id), "token_type": "portal_assessment_launch", "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

        def _extract_rows(resp):
            payload = json.loads(resp.content)["data"]
            return payload.get("reviews", payload) if isinstance(payload, dict) else payload

        # Valid token via Client() -> extracts identity & marks is_own=True
        r_valid = self.client.get("/api/v1/public/reviews", HTTP_AUTHORIZATION=f"Bearer {valid_tok}")
        self.assertEqual(r_valid.status_code, 200)
        valid_rows = _extract_rows(r_valid)
        self.assertGreater(len(valid_rows), 0)
        self.assertTrue(any(item.get("id") == str(rev.id) and item.get("is_own") is True for item in valid_rows))

        # Alternate header & query token channels extract identities consistently
        self.assertEqual(review_views._extract_user_identity(self.factory.get("/", HTTP_X_SEEKER_TOKEN=valid_tok))[0], str(self.seeker_a.id))
        self.assertEqual(review_views._extract_user_identity(self.factory.get("/", HTTP_X_RECRUITER_TOKEN=rec_tok))[0], str(self.comp_a.id))
        self.assertEqual(review_views._extract_user_identity(self.factory.get("/", HTTP_X_DEVELOPER_TOKEN=dev_tok))[0], str(self.dev_a.id))
        self.assertEqual(review_views._extract_user_identity(self.factory.get(f"/?token={valid_tok}"))[0], str(self.seeker_a.id))
        self.assertEqual(review_views._extract_user_identity(self.factory.get(f"/?jwt={valid_tok}"))[0], str(self.seeker_a.id))

        # Revoked token -> ignored, public list still 200 with non-empty rows & is_own=False
        cache.clear()
        self.fake_redis.setex(f"blacklist:{valid_tok}", 300, "1")
        pid_r, _, ids_r = review_views._extract_user_identity(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {valid_tok}"))
        self.assertIsNone(pid_r)
        self.assertEqual(ids_r, set())
        r_pub = self.client.get("/api/v1/public/reviews", HTTP_AUTHORIZATION=f"Bearer {valid_tok}")
        self.assertEqual(r_pub.status_code, 200)
        rows = _extract_rows(r_pub)
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(item.get("is_own") is False for item in rows))

        # Redis outage -> token untrusted (anonymous), public read still 200 with is_own=False
        cache.clear()
        self.fake_redis._store.clear()
        broken = MagicMock()
        broken.exists.side_effect = ConnectionError("redis://rev-secret:6379")
        with patch.object(decorators, "redis_client", broken):
            pid_d, _, ids_d = review_views._extract_user_identity(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {valid_tok}"))
            self.assertIsNone(pid_d)
            self.assertEqual(ids_d, set())
            r_pub_down = self.client.get("/api/v1/public/reviews", HTTP_AUTHORIZATION=f"Bearer {valid_tok}")
            self.assertEqual(r_pub_down.status_code, 200)
            self.assertNotIn("rev-secret", r_pub_down.content.decode("utf-8"))
            down_rows = _extract_rows(r_pub_down)
            self.assertGreater(len(down_rows), 0)
            self.assertTrue(all(item.get("is_own") is False for item in down_rows))

        # Junk / expired / embed_widget / purpose / portal_assessment_launch ignored without Redis EXISTS amplification
        self.fake_redis.exists.reset_mock()
        for bad_tok in (expired_tok, "not-a-jwt", embed_tok, reset_tok, launch_tok):
            with self.subTest(bad_tok=bad_tok[:12]):
                p_bad, _, ids_bad = review_views._extract_user_identity(self.factory.get("/", HTTP_AUTHORIZATION=f"Bearer {bad_tok}"))
                self.assertIsNone(p_bad)
                self.assertEqual(ids_bad, set())
        self.fake_redis.exists.assert_not_called()

        self.assertEqual(rev.id, Review.objects.first().id)

    # ── 4. Full Django URL-resolver + middleware integration tests ───────────

    def test_04_full_url_routing_and_middleware_private_documents(self):
        with tempfile.TemporaryDirectory() as tmp_dir, tempfile.TemporaryDirectory() as photo_dir, \
             patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir, "PHOTO_DIR": photo_dir}):
            offer_path = os.path.join(tmp_dir, "offer_letters", "offer_int.pdf")
            os.makedirs(os.path.dirname(offer_path), exist_ok=True)
            with open(offer_path, "wb") as f:
                f.write(b"%PDF-1.4 integration-offer")

            res_path = os.path.join(tmp_dir, str(self.session_a.id), "res_int.pdf")
            os.makedirs(os.path.dirname(res_path), exist_ok=True)
            with open(res_path, "wb") as f:
                f.write(b"%PDF-1.4 integration-resume")

            outside_path = os.path.join(os.path.dirname(tmp_dir), f"p3j1_out_{uuid.uuid4().hex}.pdf")
            with open(outside_path, "wb") as f:
                f.write(b"%PDF-1.4 secret-outside")
            self.addCleanup(lambda: os.path.exists(outside_path) and os.remove(outside_path))

            photo_file = os.path.join(photo_dir, "cand_int.png")
            with open(photo_file, "wb") as f:
                f.write(PNG_BYTES)
            seeker_res_path = os.path.join(tmp_dir, "seekers", str(self.seeker_a.id), "resume_int.pdf")
            os.makedirs(os.path.dirname(seeker_res_path), exist_ok=True)
            with open(seeker_res_path, "wb") as f:
                f.write(b"%PDF-1.4 seeker-resume")
            self.seeker_a.resume_file_path = seeker_res_path
            self.seeker_a.save(update_fields=["resume_file_path"])
            draft_a = ResumeDraft.objects.create(seeker=self.seeker_a, title="Int Draft", content={})
            export_path = os.path.join(tmp_dir, "seekers", str(self.seeker_a.id), "exports", f"{draft_a.id}_export.pdf")
            os.makedirs(os.path.dirname(export_path), exist_ok=True)
            with open(export_path, "wb") as f:
                f.write(b"%PDF-1.4 seeker-export")

            cand = Candidate.objects.create(
                session=self.session_a,
                seeker=self.seeker_a,
                name="Int Cand",
                email=self.seeker_a.email,
                resume_file_path=res_path,
                resume_photo_path=photo_file,
            )
            app = JobApplication.objects.create(
                seeker=self.seeker_a,
                session=self.session_a,
                candidate=cand,
                status="hired",
                offer_letter_path=offer_path,
            )
            missing_app = JobApplication.objects.create(
                seeker=self.seeker_b,
                session=self.session_a,
                candidate=cand,
                status="hired",
                offer_letter_path=os.path.join(tmp_dir, "offer_letters", "missing.pdf"),
            )

            # /uploads/ and /photos/ blocked through real URLconf & middleware
            for p in (
                "/uploads/offer_letters/offer_int.pdf",
                f"/uploads/{self.session_a.id}/res_int.pdf",
                f"/uploads/seekers/{self.seeker_a.id}/exports/{uuid.uuid4()}_export.pdf",
                "/uploads/companies/../../etc/passwd",
                "/uploads/companies/1234/logo.svg",
                "/photos/anything.png",
            ):
                with self.subTest(blocked_url=p):
                    self.assertEqual(self.client.get(p).status_code, 403)

            # /api/v1/documents/... through real URLconf & middleware
            base = f"/api/v1/documents/offer_letter/{app.id}"
            self.assertEqual(self.client.get(base).status_code, 401)
            self.assertEqual(self.client.get(base, HTTP_X_API_KEY=self.key_a.public_key).status_code, 401)
            self.assertEqual(self.client.get(base, HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_b)}").status_code, 403)
            self.assertEqual(self.client.get(base, HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.comp_b)}").status_code, 403)

            for headers in (
                {"HTTP_AUTHORIZATION": f"Bearer {self._seek_jwt(self.seeker_a)}"},
                {"HTTP_AUTHORIZATION": f"Bearer {self._rec_jwt(self.comp_a)}"},
                {"HTTP_X_API_KEY": self.key_a.secret_key},
                {"HTTP_AUTHORIZATION": f"Bearer {self._admin_jwt()}"},
            ):
                r_ok = self.client.get(base, **headers)
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok["X-Content-Type-Options"], "nosniff")
                self.assertEqual(r_ok["Cache-Control"], "private, no-store")
                self.assertEqual(r_ok["Referrer-Policy"], "no-referrer")
                self.assertEqual(b"".join(r_ok.streaming_content), b"%PDF-1.4 integration-offer")
                r_ok.close()

            # Cross-session / cross-account checks for candidate_resume, candidate_photo, seeker_resume, seeker_export
            self.assertEqual(
                self.client.get(f"/api/v1/documents/candidate_resume/{cand.id}", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.comp_b)}").status_code,
                403,
            )
            r_cr = self.client.get(f"/api/v1/documents/candidate_resume/{cand.id}", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.comp_a)}")
            self.assertEqual(r_cr.status_code, 200)
            self.assertEqual(b"".join(r_cr.streaming_content), b"%PDF-1.4 integration-resume")
            r_cr.close()
            self.assertEqual(
                self.client.get(f"/api/v1/documents/candidate_photo/{cand.id}", HTTP_AUTHORIZATION=f"Bearer {self._rec_jwt(self.comp_b)}").status_code,
                403,
            )
            r_cp = self.client.get(f"/api/v1/documents/candidate_photo/{cand.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
            self.assertEqual(r_cp.status_code, 200)
            self.assertEqual(b"".join(r_cp.streaming_content), PNG_BYTES)
            r_cp.close()
            self.assertEqual(
                self.client.get(f"/api/v1/documents/seeker_resume/{self.seeker_a.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_b)}").status_code,
                403,
            )
            r_sr = self.client.get(f"/api/v1/documents/seeker_resume/{self.seeker_a.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
            self.assertEqual(r_sr.status_code, 200)
            self.assertEqual(b"".join(r_sr.streaming_content), b"%PDF-1.4 seeker-resume")
            r_sr.close()
            self.assertEqual(
                self.client.get(f"/api/v1/documents/seeker_export/{draft_a.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_b)}").status_code,
                403,
            )
            r_se = self.client.get(f"/api/v1/documents/seeker_export/{draft_a.id}", HTTP_AUTHORIZATION=f"Bearer {self._seek_jwt(self.seeker_a)}")
            self.assertEqual(r_se.status_code, 200)
            self.assertEqual(b"".join(r_se.streaming_content), b"%PDF-1.4 seeker-export")
            r_se.close()

            # Missing file -> 404; invalid UUID -> 400
            self.assertEqual(
                self.client.get(f"/api/v1/documents/offer_letter/{missing_app.id}", HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}").status_code,
                404,
            )
            self.assertEqual(
                self.client.get("/api/v1/documents/offer_letter/not-a-uuid", HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}").status_code,
                400,
            )

            # Signed URL valid / expired / deterministic signature tamper
            signed = private_documents.build_signed_document_url("offer_letter", app.id, ttl_seconds=120)
            r_s = self.client.get(signed)
            self.assertEqual(r_s.status_code, 200)
            self.assertEqual(b"".join(r_s.streaming_content), b"%PDF-1.4 integration-offer")
            r_s.close()
            tampered = signed[:-1] + ("0" if signed[-1] != "0" else "1")
            self.assertEqual(self.client.get(tampered).status_code, 403)
            with patch("api.services.private_documents.time.time", return_value=time.time() + 3600):
                self.assertEqual(self.client.get(signed).status_code, 403)

            # Revoked JWT -> 401; Redis outage -> 503
            tok = self._seek_jwt(self.seeker_a)
            self.fake_redis.setex(f"blacklist:{tok}", 300, "1")
            self.assertEqual(self.client.get(base, HTTP_AUTHORIZATION=f"Bearer {tok}").status_code, 401)
            self.fake_redis._store.clear()
            broken = MagicMock()
            broken.exists.side_effect = ConnectionError("redis://doc-secret:6379")
            with patch.object(decorators, "redis_client", broken):
                r_503 = self.client.get(base, HTTP_AUTHORIZATION=f"Bearer {tok}")
            self.assertEqual(r_503.status_code, 503)
            self.assertNotIn("doc-secret", r_503.content.decode("utf-8"))

            # OS symlink escape test (runs when OS allows symlink creation; verifies realpath containment either way)
            link_path = os.path.join(tmp_dir, "offer_letters", "symlink_escape.pdf")
            symlink_created = False
            try:
                os.symlink(outside_path, link_path)
                symlink_created = True
            except (OSError, NotImplementedError):
                symlink_created = False

            if symlink_created:
                session_sym = Session.objects.create(
                    company=self.comp_a,
                    name="Sym Sess",
                    job_title="Engineer",
                    job_description="Sym test",
                    status="active",
                )
                sym_app = JobApplication.objects.create(
                    seeker=self.seeker_a,
                    session=session_sym,
                    candidate=cand,
                    status="hired",
                    offer_letter_path=link_path,
                )
                r_sym = self.client.get(
                    f"/api/v1/documents/offer_letter/{sym_app.id}",
                    HTTP_AUTHORIZATION=f"Bearer {self._admin_jwt()}",
                )
                self.assertEqual(r_sym.status_code, 404)
            else:
                # Fallback proof: realpath containment blocks symlink target deterministically
                fake_real = os.path.realpath(outside_path)
                with patch("api.services.private_documents.os.path.realpath", side_effect=lambda p: fake_real if p.endswith("symlink_escape.pdf") else os.path.abspath(p)):
                    self.assertIsNone(private_documents.resolve_contained_path(link_path, tmp_dir, private_documents.OFFER_LETTER_EXTENSIONS))
