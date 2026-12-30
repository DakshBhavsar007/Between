"""
Phase 3J.2 — Profile Path Validation & Public Branding Sanitization Tests
──────────────────────────────────────────────────────────────────────────
Runs strictly locally on SQLite :memory: with fake Redis, zero live DB/Redis,
zero real network calls, zero emails/SMS.
"""

import base64
import json
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.db import connections
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import Company, DeveloperAccount, JobSeekerAccount, Review, Session
from api.services import private_documents
from api.views import companies, jobs, recruiter_auth, reviews as review_views, seeker_auth, seeker_jobs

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


@override_settings(
    ROOT_URLCONF="vishleshan_backend.urls",
    ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
    SECURE_SSL_REDIRECT=False,
)
class Phase3J2ProfilePathTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert connections["default"].vendor == "sqlite"
        cls.client = Client()

    def setUp(self):
        cache.clear()
        self.fake_redis = _make_fake_redis()
        for target in (decorators, recruiter_auth, seeker_auth):
            p = patch.object(target, "redis_client", self.fake_redis)
            p.start()
            self.addCleanup(p.stop)

        self.hex32 = "a" * 32
        self.comp_a = Company.objects.create(
            name="P3J2 Co A",
            email=f"ca-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
            tier="free",
        )
        self.comp_b = Company.objects.create(
            name="P3J2 Co B",
            email=f"cb-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
            tier="free",
        )
        self.dev_a = DeveloperAccount.objects.create(
            company_name="P3J2 Dev A",
            full_name="Dev Alpha",
            email=f"da-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            is_verified=True,
            tier="free",
        )
        self.dev_b = DeveloperAccount.objects.create(
            company_name="P3J2 Dev B",
            full_name="Dev Beta",
            email=f"db-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            is_verified=True,
            tier="free",
        )
        self.seeker_a = JobSeekerAccount.objects.create(
            full_name="Seeker Alpha",
            email=f"sa-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            email_verified=True,
            phone_verified=True,
            is_active=True,
            tier="free",
        )
        self.session_a = Session.objects.create(
            company=self.comp_a,
            job_title="Security Engineer",
            job_description="Build secure backend APIs.\nLocation: Remote",
            status="active",
            criteria={"required_skills": ["Python"], "preferred_locations": ["Remote"]},
            inferred_skills=["Python"],
            rounds=[],
        )

        self.valid_png_uri = _data_uri("image/png", PNG_BYTES)
        self.valid_jpeg_uri = _data_uri("image/jpeg", JPEG_BYTES)
        self.valid_jpg_uri = _data_uri("image/jpg", JPEG_BYTES)
        self.valid_webp_uri = _data_uri("image/webp", WEBP_BYTES)

        self.comp_a_upload = f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.png"
        self.comp_b_upload = f"/uploads/companies/{self.comp_b.id}/logo_{self.hex32}.png"
        self.dev_a_upload = f"/uploads/developers/{self.dev_a.id}/avatar_{self.hex32}.jpg"
        self.dev_b_upload = f"/uploads/developers/{self.dev_b.id}/avatar_{self.hex32}.jpg"
        self.seeker_a_upload = f"/uploads/seekers/{self.seeker_a.id}/avatar_{self.hex32}.webp"

    def _rec_headers(self, company=None):
        c = company or self.comp_a
        tok = jwt.encode(
            {"company_id": str(c.id), "email": c.email, "tier": c.tier, "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

    def _dev_headers(self, dev=None):
        d = dev or self.dev_a
        tok = jwt.encode(
            {"developer_id": str(d.id), "email": d.email, "tier": d.tier, "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

    def _seeker_headers(self, seeker=None):
        s = seeker or self.seeker_a
        tok = jwt.encode(
            {"seeker_id": str(s.id), "email": s.email, "tier": s.tier, "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

    def _malicious_values(self):
        oversized = _data_uri("image/png", PNG_BYTES + b"\x00" * (private_documents.MAX_BRANDING_IMAGE_BYTES + 16))
        return [
            "https://evil.example/avatar.png",
            "http://evil.example/logo.jpg",
            "https://logos.hunter.io/google.com",
            "javascript:alert(1)",
            "vbscript:msgbox(1)",
            "//evil.example/x.png",
            "/uploads/companies/../../etc/passwd",
            f"/uploads/companies/{self.comp_a.id}/../{self.comp_b.id}/logo_{self.hex32}.png",
            f"\\uploads\\companies\\{self.comp_a.id}\\logo_{self.hex32}.png",
            f"/uploads//companies/{self.comp_a.id}/logo_{self.hex32}.png",
            f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.png?v=1",
            f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.png#x",
            f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.png\n",
            f"/uploads/companies/{self.comp_a.id}/logo_123.png",
            f"/uploads/companies/{self.comp_a.id}/logo_..png",
            f"/uploads/companies/{self.comp_a.id}/logo_{'A' * 32}.png",
            f"/uploads/companies/{str(self.comp_a.id).upper()}/logo_{self.hex32}.png",
            f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.gif",
            f"/uploads/companies/{self.comp_a.id}/logo_{self.hex32}.svg",
            f"/uploads/companies/{self.comp_a.id}/avatar_{self.hex32}.png",
            f"/uploads/developers/{self.dev_a.id}/logo_{self.hex32}.png",
            f"/uploads/seekers/{self.seeker_a.id}/logo_{self.hex32}.png",
            "/uploads/offer_letters/secret.pdf",
            "/etc/passwd",
            "   ",
            _data_uri("image/gif", GIF_BYTES),
            _data_uri("image/svg+xml", SVG_BYTES),
            _data_uri("image/png", b"<html><body>xss</body></html>"),
            _data_uri("image/png", JPEG_BYTES),
            _data_uri("image/png", GIF_BYTES),
            "data:image/png;base64,!!!not-valid-base64!!!",
            oversized,
            12345,
            ["not-a-string"],
            {"url": self.comp_a_upload},
        ]

    # ── 1. Shared helper strictness ───────────────────────────────────────────

    def test_01_shared_helpers(self):
        self.assertTrue(private_documents.is_valid_branding_upload_path(self.comp_a_upload))
        self.assertTrue(private_documents.is_valid_branding_upload_path(self.comp_a_upload, "companies", self.comp_a.id))
        self.assertTrue(private_documents.is_valid_branding_upload_path(self.dev_a_upload, "developers", self.dev_a.id))
        self.assertTrue(private_documents.is_valid_branding_upload_path(self.seeker_a_upload, "seekers", self.seeker_a.id))

        # Cross-account & mismatched entity/prefix/id
        self.assertFalse(private_documents.is_valid_branding_upload_path(self.comp_b_upload, "companies", self.comp_a.id))
        self.assertFalse(private_documents.is_valid_branding_upload_path(self.dev_a_upload, "seekers", self.dev_a.id))
        self.assertFalse(private_documents.is_valid_branding_upload_path(self.comp_a_upload, "admins", self.comp_a.id))
        self.assertFalse(private_documents.is_valid_branding_upload_path(self.comp_a_upload, "companies", "not-a-uuid"))

        # Clearing & valid data URIs
        self.assertEqual(private_documents.validate_profile_branding_value(None, "companies", self.comp_a.id), (True, None))
        self.assertEqual(private_documents.validate_profile_branding_value("", "companies", self.comp_a.id), (True, ""))
        self.assertEqual(
            private_documents.validate_profile_branding_value(f"  {self.valid_png_uri}  ", "companies", self.comp_a.id),
            (True, self.valid_png_uri),
        )
        self.assertEqual(
            private_documents.validate_profile_branding_value(self.valid_jpg_uri, "developers", self.dev_a.id),
            (True, self.valid_jpg_uri),
        )
        self.assertEqual(
            private_documents.validate_profile_branding_value(self.comp_a_upload, "companies", self.comp_a.id),
            (True, self.comp_a_upload),
        )

        # Reject cross-account & all malicious values
        self.assertEqual(
            private_documents.validate_profile_branding_value(self.comp_b_upload, "companies", self.comp_a.id),
            (False, None),
        )
        self.assertEqual(
            private_documents.validate_profile_branding_value(self.dev_b_upload, "developers", self.dev_a.id),
            (False, None),
        )
        for bad in self._malicious_values():
            self.assertEqual(
                private_documents.validate_profile_branding_value(bad, "companies", self.comp_a.id),
                (False, None),
                f"Expected rejection for {bad!r}",
            )
            self.assertEqual(
                private_documents.sanitize_public_branding_value(bad, "companies"),
                "",
                f"Expected empty sanitize output for {bad!r}",
            )

        # sanitize_public_branding_value preserves valid upload paths & PNG/JPEG/WEBP data URIs
        self.assertEqual(private_documents.sanitize_public_branding_value(self.comp_a_upload, "companies"), self.comp_a_upload)
        self.assertEqual(private_documents.sanitize_public_branding_value(self.comp_a_upload, "seekers"), "")
        self.assertEqual(private_documents.sanitize_public_branding_value(self.valid_png_uri, "companies"), self.valid_png_uri)
        self.assertEqual(private_documents.sanitize_public_branding_value(self.valid_jpeg_uri, "developers"), self.valid_jpeg_uri)
        self.assertEqual(private_documents.sanitize_public_branding_value(self.valid_webp_uri, "seekers"), self.valid_webp_uri)
        self.assertEqual(review_views._sanitize_avatar("javascript:alert(1)"), "")
        self.assertEqual(review_views._sanitize_avatar(_data_uri("image/gif", GIF_BYTES)), "")

    # ── 2. Recruiter update-profile endpoint ──────────────────────────────────

    def test_02_recruiter_update_profile_validation(self):
        self.comp_a.logo_path = self.valid_png_uri
        self.comp_a.save(update_fields=["logo_path"])

        bad_cases = self._malicious_values() + [self.comp_b_upload, self.dev_a_upload]
        for bad in bad_cases:
            resp = self.client.post(
                "/api/v1/auth/update-profile",
                data=json.dumps({"name": "Should Not Persist", "logo_path": bad}),
                content_type="application/json",
                **self._rec_headers(),
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad!r}, got {resp.status_code}")

        self.comp_a.refresh_from_db()
        self.assertEqual(self.comp_a.name, "P3J2 Co A")
        self.assertEqual(self.comp_a.logo_path, self.valid_png_uri)

        # Valid own upload path, valid data URIs, and clearing with "" and None
        for good in (self.comp_a_upload, self.valid_jpeg_uri, self.valid_webp_uri):
            resp = self.client.post(
                "/api/v1/auth/update-profile",
                data=json.dumps({"logo_path": good}),
                content_type="application/json",
                **self._rec_headers(),
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(json.loads(resp.content)["data"]["logo_path"], good)

        r_clear_empty = self.client.post(
            "/api/v1/auth/update-profile",
            data=json.dumps({"logo_path": ""}),
            content_type="application/json",
            **self._rec_headers(),
        )
        self.assertEqual(r_clear_empty.status_code, 200)
        self.assertIsNone(json.loads(r_clear_empty.content)["data"]["logo_path"])

        self.comp_a.logo_path = self.valid_png_uri
        self.comp_a.save(update_fields=["logo_path"])
        r_clear_none = self.client.put(
            "/api/v1/auth/update-profile",
            data=json.dumps({"logo_path": None}),
            content_type="application/json",
            **self._rec_headers(),
        )
        self.assertEqual(r_clear_none.status_code, 200)
        self.assertIsNone(json.loads(r_clear_none.content)["data"]["logo_path"])

    # ── 3. Developer patch_me endpoint ────────────────────────────────────────

    def test_03_developer_patch_me_validation(self):
        self.dev_a.avatar_path = self.valid_webp_uri
        self.dev_a.save(update_fields=["avatar_path"])

        bad_cases = self._malicious_values() + [self.dev_b_upload, self.comp_a_upload, self.seeker_a_upload]
        for bad in bad_cases:
            resp = self.client.patch(
                "/api/developer/auth/profile",
                data=json.dumps({"full_name": "Should Not Persist", "avatar_path": bad}),
                content_type="application/json",
                **self._dev_headers(),
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad!r}, got {resp.status_code}")

        self.dev_a.refresh_from_db()
        self.assertEqual(self.dev_a.full_name, "Dev Alpha")
        self.assertEqual(self.dev_a.avatar_path, self.valid_webp_uri)

        # Valid own upload path, valid data URI, and clearing with "" and None
        for good in (self.dev_a_upload, self.valid_png_uri, self.valid_jpeg_uri):
            resp = self.client.patch(
                "/api/developer/auth/profile",
                data=json.dumps({"avatar_path": good}),
                content_type="application/json",
                **self._dev_headers(),
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(json.loads(resp.content)["data"]["avatar_path"], good)

        r_clear = self.client.patch(
            "/api/developer/auth/profile",
            data=json.dumps({"avatar_path": ""}),
            content_type="application/json",
            **self._dev_headers(),
        )
        self.assertEqual(r_clear.status_code, 200)
        self.assertEqual(json.loads(r_clear.content)["data"]["avatar_path"], "")

        r_clear_none = self.client.patch(
            "/api/developer/auth/profile",
            data=json.dumps({"avatar_path": None}),
            content_type="application/json",
            **self._dev_headers(),
        )
        self.assertEqual(r_clear_none.status_code, 200)
        self.assertEqual(json.loads(r_clear_none.content)["data"]["avatar_path"], "")

    # ── 4. Public serializers sanitize poisoned DB rows & keep valid images ───

    def test_04_public_serializers_sanitize_poisoned_and_preserve_valid(self):
        poisoned_values = [
            "https://evil.example/tracker.png",
            "javascript:alert(1)",
            "/uploads/companies/../../etc/passwd",
            f"/uploads/companies/{self.comp_a.id}/logo_123.png",
            _data_uri("image/gif", GIF_BYTES),
            _data_uri("image/svg+xml", SVG_BYTES),
            _data_uri("image/png", b"<script>alert(1)</script>"),
        ]

        Review.objects.create(
            seeker=self.seeker_a,
            company=self.comp_a,
            user_type="job_seeker",
            rating=5,
            text="Solid engineering interview process all around.",
        )
        Review.objects.create(
            developer=self.dev_a,
            company=None,
            user_type="developer",
            rating=5,
            text="Clean API experience and helpful docs overall.",
        )
        Review.objects.create(
            recruiter=self.comp_a,
            company=None,
            user_type="recruiter",
            rating=5,
            text="Smooth workflow for managing hiring pipelines.",
        )

        for poisoned in poisoned_values:
            cache.clear()
            self.comp_a.logo_path = poisoned
            self.comp_a.save(update_fields=["logo_path"])
            self.dev_a.avatar_path = poisoned
            self.dev_a.save(update_fields=["avatar_path"])
            self.seeker_a.avatar_path = poisoned
            self.seeker_a.save(update_fields=["avatar_path"])

            # public_seeker_profile
            r_seeker = self.client.get(f"/api/v1/public/seekers/{self.seeker_a.id}")
            self.assertEqual(r_seeker.status_code, 200)
            self.assertEqual(json.loads(r_seeker.content)["data"]["avatar_path"], "")

            # public_developer_profile
            r_dev = self.client.get(f"/api/v1/public/developers/{self.dev_a.id}")
            self.assertEqual(r_dev.status_code, 200)
            self.assertEqual(json.loads(r_dev.content)["data"]["avatar_path"], "")

            # public_list_reviews (covers seeker, developer, recruiter authors)
            r_revs = self.client.get("/api/v1/public/reviews")
            self.assertEqual(r_revs.status_code, 200)
            for rev in json.loads(r_revs.content)["data"]["reviews"]:
                self.assertEqual(rev["author"]["avatar_path"], "")
                self.assertEqual(rev["author"]["avatar_url"], "")

            # companies (public list + detail)
            r_comp = self.client.get(f"/api/v1/public/companies/{self.comp_a.id}")
            self.assertEqual(r_comp.status_code, 200)
            self.assertIsNone(json.loads(r_comp.content)["data"]["logo_path"])

            # public jobs
            r_jobs = self.client.get("/api/v1/public/jobs")
            self.assertEqual(r_jobs.status_code, 200)
            for job in json.loads(r_jobs.content)["data"]["jobs"]:
                self.assertIsNone(job["company_logo_path"])

            # seeker jobs
            r_sjobs = self.client.get("/api/v1/seeker/jobs", **self._seeker_headers())
            self.assertEqual(r_sjobs.status_code, 200)
            for job in json.loads(r_sjobs.content)["data"]["jobs"]:
                self.assertIsNone(job["company_logo_path"])

            # authenticated read endpoints sanitize legacy poisoned values too
            r_sme = self.client.get("/api/v1/seeker/auth/me", **self._seeker_headers())
            self.assertEqual(r_sme.status_code, 200)
            self.assertIsNone(json.loads(r_sme.content)["data"]["avatar_path"])
            self.assertIsNone(json.loads(r_sme.content)["data"]["avatar_url"])

            r_dme = self.client.get("/api/developer/auth/me", **self._dev_headers())
            self.assertEqual(r_dme.status_code, 200)
            self.assertEqual(json.loads(r_dme.content)["data"]["avatar_path"], "")

            r_rme = self.client.get("/api/v1/auth/me", **self._rec_headers())
            self.assertEqual(r_rme.status_code, 200)
            self.assertIsNone(json.loads(r_rme.content)["data"]["logo_path"])

        # Legitimate upload paths and PNG/JPEG/WEBP data URIs are preserved everywhere
        for comp_val, dev_val, seek_val in (
            (self.comp_a_upload, self.dev_a_upload, self.seeker_a_upload),
            (self.valid_png_uri, self.valid_jpeg_uri, self.valid_webp_uri),
        ):
            cache.clear()
            self.comp_a.logo_path = comp_val
            self.comp_a.save(update_fields=["logo_path"])
            self.dev_a.avatar_path = dev_val
            self.dev_a.save(update_fields=["avatar_path"])
            self.seeker_a.avatar_path = seek_val
            self.seeker_a.save(update_fields=["avatar_path"])

            self.assertEqual(
                json.loads(self.client.get(f"/api/v1/public/seekers/{self.seeker_a.id}").content)["data"]["avatar_path"],
                seek_val,
            )
            self.assertEqual(
                json.loads(self.client.get(f"/api/v1/public/developers/{self.dev_a.id}").content)["data"]["avatar_path"],
                dev_val,
            )
            revs_by_type = {
                r["user_type"]: r["author"]["avatar_path"]
                for r in json.loads(self.client.get("/api/v1/public/reviews").content)["data"]["reviews"]
            }
            self.assertEqual(revs_by_type["job_seeker"], seek_val)
            self.assertEqual(revs_by_type["developer"], dev_val)
            self.assertEqual(revs_by_type["recruiter"], comp_val)

            self.assertEqual(
                json.loads(self.client.get(f"/api/v1/public/companies/{self.comp_a.id}").content)["data"]["logo_path"],
                comp_val,
            )
            jobs_list = json.loads(self.client.get("/api/v1/public/jobs").content)["data"]["jobs"]
            self.assertEqual(jobs_list[0]["company_logo_path"], comp_val)
            sjobs_list = json.loads(
                self.client.get("/api/v1/seeker/jobs", **self._seeker_headers()).content
            )["data"]["jobs"]
            self.assertEqual(sjobs_list[0]["company_logo_path"], comp_val)

        # JobRecommendationAgent primary TF-IDF & fallback branches sanitize poisoned logo_path
        from agents.job_recommendation_agent import JobRecommendationAgent
        self.comp_a.logo_path = "javascript:alert(1)"
        self.comp_a.save(update_fields=["logo_path"])
        agent = JobRecommendationAgent()
        primary_jobs = agent.recommend_jobs(["python"], 0, "Remote", limit=5)
        self.assertTrue(len(primary_jobs) > 0)
        self.assertTrue(all(j["company_logo_path"] is None for j in primary_jobs))
        with patch("sklearn.feature_extraction.text.TfidfVectorizer", side_effect=RuntimeError("force fallback")):
            fb_jobs = agent.recommend_jobs(["python"], 0, "Remote", limit=5)
        self.assertTrue(len(fb_jobs) > 0)
        self.assertTrue(all(j["company_logo_path"] is None for j in fb_jobs))
