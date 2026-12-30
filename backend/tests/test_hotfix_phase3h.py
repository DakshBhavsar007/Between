"""Phase 3H regression tests: signup email verification -> cross-login & embed widget least-privilege."""

import json
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    Company,
    DeveloperAPIKey,
    DeveloperAccount,
    EmbedToken,
    JobSeekerAccount,
)
from api.views import (
    github_auth,
    google_auth,
    parse,
    recruiter_auth,
    seeker_auth,
    sessions,
    verification,
)
from api.views.developer import (
    auth as dev_auth,
    embed as dev_embed,
    keys as dev_keys,
)


class HotfixPhase3HTests(TestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.dev = DeveloperAccount.objects.create(
            company_name="Embed Dev Co",
            full_name="Embed Dev",
            email=f"ed-{uuid.uuid4().hex[:6]}@example.com",
            password_hash=dev_auth.pwd_context.hash("DevPass123!"),
            tier="business",
            is_verified=True,
        )
        self.dev_key = DeveloperAPIKey.objects.create(
            developer=self.dev,
            key_name="Prod",
            secret_key=f"vish_live_{uuid.uuid4().hex}",
            public_key=f"vish_pub_{uuid.uuid4().hex}",
            environment="production",
            is_active=True,
        )

    def _send_and_verify_email_otp(self, role, send_email_str, verify_email_str, remote_addr="10.9.0.1"):
        captured = {}

        def _fake_send(to_email, subject, html_body, text_body):
            # Extract 6-digit OTP from plain text body (never logged/printed)
            digits = "".join(ch for ch in text_body if ch.isdigit())
            captured["otp"] = digits[:6]
            return True

        with patch.object(verification, "send_email", side_effect=_fake_send):
            r_send = verification.send_email_otp(
                self.factory.post(
                    "/api/v1/auth/verification/send-email-otp",
                    data=json.dumps({"email": send_email_str, "role": role, "is_signup": True}),
                    content_type="application/json",
                    REMOTE_ADDR=remote_addr,
                )
            )
        self.assertEqual(r_send.status_code, 200)
        self.assertEqual(len(captured.get("otp", "")), 6)

        # Clear Django LocMemCache to prove OTPs live in shared Redis (multi-worker safe).
        cache.clear()

        r_ver = verification.verify_email_otp(
            self.factory.post(
                "/api/v1/auth/verification/verify-email-otp",
                data=json.dumps({"email": verify_email_str, "role": role, "otp": captured["otp"]}),
                content_type="application/json",
                REMOTE_ADDR=remote_addr,
            )
        )
        self.assertEqual(r_ver.status_code, 200)
        # Clear LocMemCache again to prove signup proof lives in shared Redis.
        cache.clear()
        return json.loads(r_ver.content)["data"]

    # ── Task 1: Signup verification -> cross-login ────────────────────────────
    def test_01_recruiter_signup_proof_enables_cross_login_and_blocks_client_flags(self):
        email_mixed = f"Rec-{uuid.uuid4().hex[:6]}@Example.COM"
        email_norm = email_mixed.lower()

        # Client boolean flag without proof must stay unverified and cannot cross-login.
        no_proof_email = f"noproof-{uuid.uuid4().hex[:6]}@example.com"
        r_np = recruiter_auth.register(
            self.factory.post(
                "/api/v1/auth/register",
                data=json.dumps({
                    "name": "NoProof Co",
                    "email": no_proof_email,
                    "password": "Password1!",
                    "email_verified": True,
                }),
                content_type="application/json",
            )
        )
        self.assertEqual(r_np.status_code, 200)
        self.assertFalse(Company.objects.get(email=no_proof_email).email_verified)
        np_jwt = json.loads(r_np.content)["data"]["jwt_token"]
        self.assertEqual(
            recruiter_auth.cross_portal_login(
                self.factory.post(
                    "/api/v1/auth/cross-login",
                    data=json.dumps({"token": np_jwt, "target_role": "developer"}),
                    content_type="application/json",
                )
            ).status_code,
            403,
        )

        # Pre-signup OTP verification yields a single-use server-side proof (case-insensitive).
        ver_data = self._send_and_verify_email_otp("recruiter", email_mixed, email_norm, remote_addr="10.9.0.1")
        proof = ver_data.get("verification_proof")
        self.assertTrue(proof)

        # Wrong role / wrong email cannot consume the proof.
        wrong_email = f"wrong-{uuid.uuid4().hex[:6]}@example.com"
        r_wrong = seeker_auth.register(
            self.factory.post(
                "/api/v1/seeker/auth/register",
                data=json.dumps({
                    "full_name": "Wrong Role",
                    "email": wrong_email,
                    "password": "Password1!",
                    "email_verification_proof": proof,
                }),
                content_type="application/json",
            )
        )
        self.assertEqual(r_wrong.status_code, 201)
        self.assertFalse(JobSeekerAccount.objects.get(email=wrong_email).email_verified)

        # Real recruiter signup consumes the proof and sets email_verified=True server-side.
        r_reg = recruiter_auth.register(
            self.factory.post(
                "/api/v1/auth/register",
                data=json.dumps({
                    "name": "Verified Co",
                    "email": email_mixed,
                    "password": "Password1!",
                    "email_verification_proof": proof,
                }),
                content_type="application/json",
            )
        )
        self.assertEqual(r_reg.status_code, 200)
        comp = Company.objects.get(email=email_norm)
        self.assertTrue(comp.email_verified)
        rec_jwt = json.loads(r_reg.content)["data"]["jwt_token"]

        # Mixed-case login succeeds for recruiter stored lowercase.
        r_login_mc = recruiter_auth.login(
            self.factory.post(
                "/api/v1/auth/login",
                data=json.dumps({"email": email_mixed, "password": "Password1!"}),
                content_type="application/json",
                REMOTE_ADDR="10.9.0.11",
            )
        )
        self.assertEqual(r_login_mc.status_code, 200)

        # Non-string email returns 400 instead of 500.
        r_bad_type = recruiter_auth.register(
            self.factory.post(
                "/api/v1/auth/register",
                data=json.dumps({"name": "Bad", "email": ["a@b.com"], "password": "Password1!"}),
                content_type="application/json",
                REMOTE_ADDR="10.9.0.12",
            )
        )
        self.assertEqual(r_bad_type.status_code, 400)

        # Proof cannot be replayed (already consumed).
        self.assertFalse(verification.consume_email_verification_proof("recruiter", email_norm, proof))

        # Now cross-portal login to developer succeeds.
        r_cross = recruiter_auth.cross_portal_login(
            self.factory.post(
                "/api/v1/auth/cross-login",
                data=json.dumps({"token": rec_jwt, "target_role": "developer"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_cross.status_code, 200)
        self.assertTrue(json.loads(r_cross.content)["data"]["jwt_token"])

    def test_02_seeker_and_developer_signup_proof_and_cross_login(self):
        # Seeker pre-signup OTP -> register -> cross-login to recruiter
        s_email = f"Seek-{uuid.uuid4().hex[:6]}@Example.COM"
        s_ver = self._send_and_verify_email_otp("seeker", s_email, s_email.lower(), remote_addr="10.9.0.2")
        r_s = seeker_auth.register(
            self.factory.post(
                "/api/v1/seeker/auth/register",
                data=json.dumps({
                    "full_name": "Verified Seeker",
                    "email": s_email,
                    "password": "Password1!",
                    "email_verification_proof": s_ver["verification_proof"],
                }),
                content_type="application/json",
            )
        )
        self.assertEqual(r_s.status_code, 201)
        s_obj = JobSeekerAccount.objects.get(email=s_email.lower())
        self.assertTrue(s_obj.email_verified)
        s_jwt = json.loads(r_s.content)["data"]["seeker_token"]
        r_sc = recruiter_auth.cross_portal_login(
            self.factory.post(
                "/api/v1/auth/cross-login",
                data=json.dumps({"token": s_jwt, "target_role": "recruiter"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_sc.status_code, 200)

        # Developer pre-signup OTP -> register -> cross-login to recruiter
        d_email = f"Dev-{uuid.uuid4().hex[:6]}@Example.COM"
        d_ver = self._send_and_verify_email_otp("developer", d_email, d_email.lower(), remote_addr="10.9.0.3")
        r_d = dev_auth.register(
            self.factory.post(
                "/api/developer/auth/register",
                data=json.dumps({
                    "company_name": "Verified Dev",
                    "email": d_email,
                    "password": "Password1!",
                    "email_verification_proof": d_ver["verification_proof"],
                }),
                content_type="application/json",
            )
        )
        self.assertEqual(r_d.status_code, 200)
        d_obj = DeveloperAccount.objects.get(email=d_email.lower())
        self.assertTrue(d_obj.is_verified)
        # Mixed-case developer login succeeds.
        self.assertEqual(
            dev_auth.login(
                self.factory.post(
                    "/api/developer/auth/login",
                    data=json.dumps({"email": d_email, "password": "Password1!"}),
                    content_type="application/json",
                    REMOTE_ADDR="10.9.0.13",
                )
            ).status_code,
            200,
        )
        d_jwt = json.loads(r_d.content)["data"]["jwt_token"]
        r_dc = recruiter_auth.cross_portal_login(
            self.factory.post(
                "/api/v1/auth/cross-login",
                data=json.dumps({"token": d_jwt, "target_role": "recruiter"}),
                content_type="application/json",
            )
        )
        self.assertEqual(r_dc.status_code, 200)

    def test_03_post_signup_otp_verifies_existing_mixed_case_users(self):
        legacy_email = f"Legacy-{uuid.uuid4().hex[:6]}@Example.com"
        comp = Company.objects.create(
            name="Legacy Co",
            email=legacy_email,
            password_hash=recruiter_auth.pwd_context.hash("Pass1234!"),
            email_verified=False,
        )
        captured = {}
        with patch.object(
            verification,
            "send_email",
            side_effect=lambda to_email, subject, html_body, text_body: captured.setdefault(
                "otp", "".join(ch for ch in text_body if ch.isdigit())[:6]
            )
            and True,
        ):
            r_send = verification.send_email_otp(
                self.factory.post(
                    "/api/v1/auth/verification/send-email-otp",
                    data=json.dumps({"email": legacy_email.lower(), "role": "recruiter", "is_signup": False}),
                    content_type="application/json",
                    REMOTE_ADDR="10.9.0.4",
                )
            )
        self.assertEqual(r_send.status_code, 200)
        cache.clear()
        r_ver = verification.verify_email_otp(
            self.factory.post(
                "/api/v1/auth/verification/verify-email-otp",
                data=json.dumps({"email": legacy_email.lower(), "role": "recruiter", "otp": captured["otp"]}),
                content_type="application/json",
                REMOTE_ADDR="10.9.0.4",
            )
        )
        self.assertEqual(r_ver.status_code, 200)
        comp.refresh_from_db()
        self.assertTrue(comp.email_verified)
        self.assertNotIn("verification_proof", json.loads(r_ver.content)["data"])

    def test_04_google_and_github_verified_login_enable_cross_login(self):
        # Google recruiter login
        g_email = f"grec-{uuid.uuid4().hex[:6]}@example.com"
        with patch.object(google_auth, "verify_google_token", return_value={"email": g_email, "name": "Google Rec"}):
            rg = google_auth.recruiter_auth_google(
                self.factory.post(
                    "/api/v1/auth/login-google",
                    data=json.dumps({"credential": "fake-token"}),
                    content_type="application/json",
                )
            )
        self.assertEqual(rg.status_code, 200)
        g_jwt = json.loads(rg.content)["data"]["jwt_token"]
        self.assertTrue(Company.objects.get(email=g_email).email_verified)
        self.assertEqual(
            recruiter_auth.cross_portal_login(
                self.factory.post(
                    "/api/v1/auth/cross-login",
                    data=json.dumps({"token": g_jwt, "target_role": "developer"}),
                    content_type="application/json",
                )
            ).status_code,
            200,
        )

        # GitHub seeker login
        gh_email = f"ghsk-{uuid.uuid4().hex[:6]}@example.com"
        with patch.object(github_auth, "verify_github_code", return_value={"email": gh_email, "name": "GH Seeker"}):
            rh = github_auth.seeker_auth_github(
                self.factory.post(
                    "/api/v1/seeker/auth/login-github",
                    data=json.dumps({"code": "fake-code"}),
                    content_type="application/json",
                )
            )
        self.assertEqual(rh.status_code, 200)
        gh_jwt = json.loads(rh.content)["data"]["seeker_token"]
        self.assertTrue(JobSeekerAccount.objects.get(email=gh_email).email_verified)
        self.assertEqual(
            recruiter_auth.cross_portal_login(
                self.factory.post(
                    "/api/v1/auth/cross-login",
                    data=json.dumps({"token": gh_jwt, "target_role": "recruiter"}),
                    content_type="application/json",
                )
            ).status_code,
            200,
        )

    # ── Task 2: Embed widget full flow + strict scoping ───────────────────────
    def _mock_parse_agents(self):
        fake_parser = MagicMock()

        async def _fake_parse(path, ext):
            return {"parsed": {"name": "Jane Embed", "email": "jane@example.com", "skills": ["Python"]}}

        fake_parser.parse = _fake_parse
        fake_norm = MagicMock()

        async def _fake_norm(skills):
            return skills

        fake_norm.normalize = _fake_norm
        return fake_parser, fake_norm

    def test_05_embed_widget_validate_and_parse_full_flow_with_least_privilege(self):
        et = EmbedToken.objects.create(
            developer=self.dev,
            token=f"vish_embed_{uuid.uuid4().hex}",
            allowed_domain="localhost",
            permissions=["read", "upload"],
            is_active=True,
        )
        # Missing/wrong origin still rejected 403
        self.assertEqual(
            dev_embed.validate_embed_token(
                self.factory.get(f"/api/v1/developer/embed/validate?token={et.token}")
            ).status_code,
            403,
        )
        self.assertEqual(
            dev_embed.validate_embed_token(
                self.factory.get(
                    f"/api/v1/developer/embed/validate?token={et.token}",
                    HTTP_ORIGIN="https://evil.example.com",
                )
            ).status_code,
            403,
        )

        # Matching origin issues scoped embed JWT
        r_val = dev_embed.validate_embed_token(
            self.factory.get(
                f"/api/v1/developer/embed/validate?token={et.token}",
                HTTP_ORIGIN="http://localhost:5173",
            )
        )
        self.assertEqual(r_val.status_code, 200)
        emb_jwt = json.loads(r_val.content)["data"]["jwt"]

        # POST /api/v1/parse succeeds with mocked parser & active upload-permitted embed JWT
        fake_parser, fake_norm = self._mock_parse_agents()
        with patch.object(parse, "ResumeParsingAgent", return_value=fake_parser), \
             patch.object(parse, "SkillNormalizationAgent", return_value=fake_norm):
            r_parse = parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("resume.txt", b"Jane Embed Python", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {emb_jwt}",
                )
            )
        self.assertEqual(r_parse.status_code, 200)
        parsed = json.loads(r_parse.content)["data"]
        self.assertEqual(parsed["name"], "Jane Embed")
        self.assertEqual(parsed["skills"], ["Python"])

        # Same embed JWT must STILL be rejected on all non-widget endpoints
        self.assertEqual(
            dev_keys.keys_root(self.factory.get("/api/developer/keys", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")).status_code,
            403,
        )
        self.assertEqual(
            sessions.session_root(self.factory.get("/api/v1/sessions", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")).status_code,
            401,
        )
        self.assertEqual(
            parse.global_match(
                self.factory.post("/api/v1/match", data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")
            ).status_code,
            401,
        )
        self.assertEqual(
            parse.global_chat(
                self.factory.post("/api/v1/chat", data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")
            ).status_code,
            401,
        )
        self.assertEqual(
            recruiter_auth.cross_portal_login(
                self.factory.post(
                    "/api/v1/auth/cross-login",
                    data=json.dumps({"token": emb_jwt, "target_role": "recruiter"}),
                    content_type="application/json",
                )
            ).status_code,
            403,
        )
        # Wrong HTTP method on /api/v1/parse rejected
        self.assertEqual(
            parse.parse_resume(
                self.factory.get("/api/v1/parse", HTTP_AUTHORIZATION=f"Bearer {emb_jwt}")
            ).status_code,
            401,
        )

        # Read-only embed token (without 'upload') rejected 403
        et_ro = EmbedToken.objects.create(
            developer=self.dev,
            token=f"vish_embed_{uuid.uuid4().hex}",
            allowed_domain="localhost",
            permissions=["read"],
            is_active=True,
        )
        ro_jwt = jwt.encode(
            {
                "developer_id": str(self.dev.id),
                "embed_token_id": str(et_ro.id),
                "scope": "embed_widget",
                "permissions": ["read"],
                "exp": timezone.now() + timedelta(hours=1),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertEqual(
            parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("r.txt", b"hi", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {ro_jwt}",
                )
            ).status_code,
            403,
        )

        # Revoking the embed token immediately invalidates its issued JWT
        et.is_active = False
        et.save(update_fields=["is_active"])
        self.assertEqual(
            parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("r.txt", b"hi", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {emb_jwt}",
                )
            ).status_code,
            401,
        )

        # Expired embed token rejected on both validate and parse
        et.is_active = True
        et.expires_at = timezone.now() - timedelta(minutes=1)
        et.save(update_fields=["is_active", "expires_at"])
        self.assertEqual(
            dev_embed.validate_embed_token(
                self.factory.get(
                    f"/api/v1/developer/embed/validate?token={et.token}",
                    HTTP_ORIGIN="http://localhost:5173",
                )
            ).status_code,
            401,
        )
        self.assertEqual(
            parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("r.txt", b"hi", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {emb_jwt}",
                )
            ).status_code,
            401,
        )

        # Even with zero active DeveloperAPIKey rows, embed parse remains rate-limited
        et.expires_at = None
        et.save(update_fields=["expires_at"])
        DeveloperAPIKey.objects.filter(developer=self.dev).update(is_active=False)
        with patch.object(parse, "ResumeParsingAgent", return_value=fake_parser), \
             patch.object(parse, "SkillNormalizationAgent", return_value=fake_norm):
            r_nokey = parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("r.txt", b"hi", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {emb_jwt}",
                )
            )
        self.assertEqual(r_nokey.status_code, 200)
        from api import decorators as dec
        self.assertIsNotNone(dec.redis_client.get(f"rl:embed:{et.id}:{timezone.now().strftime('%Y-%m')}:parse"))

        # Banning the developer immediately invalidates validate AND active embed JWT
        self.dev.is_banned = True
        self.dev.save(update_fields=["is_banned"])
        self.assertEqual(
            dev_embed.validate_embed_token(
                self.factory.get(
                    f"/api/v1/developer/embed/validate?token={et.token}",
                    HTTP_ORIGIN="http://localhost:5173",
                )
            ).status_code,
            403,
        )
        self.assertEqual(
            parse.parse_resume(
                self.factory.post(
                    "/api/v1/parse",
                    {"file": SimpleUploadedFile("r.txt", b"hi", content_type="text/plain")},
                    HTTP_AUTHORIZATION=f"Bearer {emb_jwt}",
                )
            ).status_code,
            401,
        )
