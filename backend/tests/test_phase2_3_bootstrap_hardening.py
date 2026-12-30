"""
Phase 2.3 — Bootstrap Admin Authorization Hardening Tests
─────────────────────────────────────────────────────────
Covers:
- hiring_manager without an AdminUser row cannot self-assign via bootstrap fallback
- hiring_manager with an active AdminUser row continues working
- Configured bootstrap super_admin can use fallback; unset ADMIN_EMAIL fails closed
- Inactive & support_admin accounts matching ADMIN_EMAIL cannot bypass eligibility
- Arbitrary email assignment rejected
- admin_login fails closed (503) when ADMIN_EMAIL or ADMIN_PASSWORD is unset
  and never accepts hardcoded legacy defaults or exposes passwords
- Explicitly configured ADMIN_EMAIL / ADMIN_PASSWORD works as expected
- Request-supplied role / actor_role / actor_email cannot override JWT claims

Runs strictly against isolated in-memory SQLite (zero Neon DB contact, zero emails).
"""

from datetime import timedelta
import json
import os
import unittest
from unittest.mock import patch

from django.test import RequestFactory
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    AdminAuditLog,
    AdminUser,
    Candidate,
    CandidateNote,
    Company,
    Session,
)
from api.views import admin_pipeline, admin_views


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


class Phase23BootstrapHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(name="Between", email="hiring@between.indevs.in", password_hash="x")
        self.session = Session.objects.create(
            company=self.company, name="Drive", job_title="Intern", job_description="JD"
        )
        self.candidate = Candidate.objects.create(
            session=self.session,
            name="Cand One",
            email="cand@example.com",
            normalized_email="cand@example.com",
            pipeline_stage="applied",
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        AdminAuditLog.objects.all().delete()
        CandidateNote.objects.all().delete()
        Candidate.objects.all().delete()
        Session.objects.all().delete()
        Company.objects.all().delete()
        AdminUser.objects.all().delete()

    def _req(self, method, path, token="", payload=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        if method == "GET":
            return self.factory.get(path, **headers)
        return self.factory.post(
            path,
            data=json.dumps(payload or {}),
            content_type="application/json",
            **headers,
        )

    def test_hiring_manager_without_adminuser_cannot_self_assign_via_fallback(self):
        hm_token = _make_admin_jwt("hm.nodb@between.indevs.in", "hiring_manager")
        with patch.dict(os.environ, {"ADMIN_EMAIL": "bootstrap@between.indevs.in"}, clear=False):
            meta = json.loads(
                admin_pipeline.pipeline_meta(self._req("GET", "/api/v1/admin/recruitment/pipeline/meta", hm_token)).content
            )["data"]
            self.assertNotIn("hm.nodb@between.indevs.in", [r["email"] for r in meta["assignable_recruiters"]])
            self.assertNotIn("bootstrap@between.indevs.in", [r["email"] for r in meta["assignable_recruiters"]])

            # Self-assign rejected
            r1 = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    hm_token,
                    {"assigned_recruiter_email": "hm.nodb@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r1.status_code, 400)
            self.assertEqual(json.loads(r1.content)["data"]["code"], "recruiter_not_found")

            # Assigning bootstrap email as hiring_manager without DB row rejected
            r2 = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    hm_token,
                    {"assigned_recruiter_email": "bootstrap@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r2.status_code, 400)
            self.assertEqual(json.loads(r2.content)["data"]["code"], "recruiter_not_found")

            # Creating candidate self-assigned without DB row also rejected
            r3 = admin_pipeline.pipeline_candidates_root(
                self._req(
                    "POST",
                    "/api/v1/admin/recruitment/pipeline/candidates",
                    hm_token,
                    {
                        "session_id": str(self.session.id),
                        "name": "New Cand",
                        "email": "newcand@example.com",
                        "assigned_recruiter_email": "hm.nodb@between.indevs.in",
                    },
                )
            )
            self.assertEqual(r3.status_code, 400)
            self.assertEqual(json.loads(r3.content)["data"]["code"], "recruiter_not_found")

            # Once backed by an active AdminUser row, normal assignment works
            AdminUser.objects.create(
                email="hm.nodb@between.indevs.in",
                full_name="HM DB",
                password_hash="x",
                role="hiring_manager",
                is_active=True,
            )
            r_ok = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    hm_token,
                    {"assigned_recruiter_email": "hm.nodb@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r_ok.status_code, 200)

    def test_configured_bootstrap_super_admin_fallback_and_unset_fails_closed(self):
        sup_token = _make_admin_jwt("bootstrap@between.indevs.in", "super_admin")

        # Unset ADMIN_EMAIL disables fallback even for super_admin
        with patch.dict(os.environ, {"ADMIN_EMAIL": ""}, clear=False):
            meta_empty = json.loads(
                admin_pipeline.pipeline_meta(self._req("GET", "/api/v1/admin/recruitment/pipeline/meta", sup_token)).content
            )["data"]
            self.assertEqual(meta_empty["assignable_recruiters"], [])
            denied = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    sup_token,
                    {"assigned_recruiter_email": "bootstrap@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(denied.status_code, 400)

        # Explicitly configured ADMIN_EMAIL works for super_admin only
        with patch.dict(os.environ, {"ADMIN_EMAIL": "bootstrap@between.indevs.in"}, clear=False):
            meta = json.loads(
                admin_pipeline.pipeline_meta(self._req("GET", "/api/v1/admin/recruitment/pipeline/meta", sup_token)).content
            )["data"]
            self.assertIn("bootstrap@between.indevs.in", [r["email"] for r in meta["assignable_recruiters"]])
            ok = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    sup_token,
                    {"assigned_recruiter_email": "bootstrap@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(json.loads(ok.content)["data"]["assigned_recruiter_email"], "bootstrap@between.indevs.in")

            # Arbitrary email still rejected even for super_admin
            arb = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    sup_token,
                    {"assigned_recruiter_email": "random@outside.example"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(arb.status_code, 400)

    def test_inactive_and_support_admin_matching_bootstrap_email_cannot_bypass(self):
        sup_token = _make_admin_jwt("bootstrap@between.indevs.in", "super_admin")
        AdminUser.objects.create(
            email="bootstrap@between.indevs.in",
            full_name="Inactive Bootstrap",
            password_hash="x",
            role="super_admin",
            is_active=False,
        )
        with patch.dict(os.environ, {"ADMIN_EMAIL": "bootstrap@between.indevs.in"}, clear=False):
            r_inact = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    sup_token,
                    {"assigned_recruiter_email": "bootstrap@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r_inact.status_code, 400)
            self.assertEqual(json.loads(r_inact.content)["data"]["code"], "recruiter_inactive")

            AdminUser.objects.filter(email="bootstrap@between.indevs.in").update(
                is_active=True, role="support_admin"
            )
            r_sup = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    sup_token,
                    {"assigned_recruiter_email": "bootstrap@between.indevs.in"},
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r_sup.status_code, 400)
            self.assertEqual(json.loads(r_sup.content)["data"]["code"], "recruiter_role_not_eligible")

    def test_request_body_cannot_override_jwt_identity_or_role(self):
        hm_token = _make_admin_jwt("hm.nodb@between.indevs.in", "hiring_manager")
        with patch.dict(os.environ, {"ADMIN_EMAIL": "bootstrap@between.indevs.in"}, clear=False):
            r = admin_pipeline.pipeline_candidate_assign(
                self._req(
                    "POST",
                    f"/api/v1/admin/recruitment/pipeline/candidates/{self.candidate.id}/assign",
                    hm_token,
                    {
                        "assigned_recruiter_email": "bootstrap@between.indevs.in",
                        "actor_role": "super_admin",
                        "actor_email": "bootstrap@between.indevs.in",
                        "role": "super_admin",
                        "is_admin": True,
                    },
                ),
                str(self.candidate.id),
            )
            self.assertEqual(r.status_code, 400)
            self.assertEqual(json.loads(r.content)["data"]["code"], "recruiter_not_found")

    def test_admin_login_fails_closed_when_env_missing_and_works_when_configured(self):
        fake_pw = "Str0ng!TestOnlyPass"
        with patch("api.views.admin_views.redis_client") as mock_redis:
            mock_redis.incr.return_value = 1

            # Missing both env vars -> 503 fail closed (known legacy default rejected!)
            with patch.dict(os.environ, {"ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""}, clear=False):
                r_missing = admin_views.admin_login(
                    self._req(
                        "POST",
                        "/api/v1/admin/auth/login",
                        payload={"email": "admin@between.com", "password": "legacy-test-input"},
                    )
                )
                self.assertEqual(r_missing.status_code, 503)
                self.assertNotIn("legacy-test-input", r_missing.content.decode("utf-8"))

            # Missing password only -> 503 fail closed
            with patch.dict(os.environ, {"ADMIN_EMAIL": "root@between.indevs.in", "ADMIN_PASSWORD": ""}, clear=False):
                r_nopw = admin_views.admin_login(
                    self._req(
                        "POST",
                        "/api/v1/admin/auth/login",
                        payload={"email": "root@between.indevs.in", "password": fake_pw},
                    )
                )
                self.assertEqual(r_nopw.status_code, 503)
                self.assertNotIn(fake_pw, r_nopw.content.decode("utf-8"))

            # Explicitly configured credentials -> 200 OK & JWT issued
            with patch.dict(
                os.environ,
                {"ADMIN_EMAIL": "root@between.indevs.in", "ADMIN_PASSWORD": fake_pw},
                clear=False,
            ):
                r_wrong = admin_views.admin_login(
                    self._req(
                        "POST",
                        "/api/v1/admin/auth/login",
                        payload={"email": "root@between.indevs.in", "password": "wrong-password"},
                    )
                )
                self.assertEqual(r_wrong.status_code, 401)
                self.assertNotIn(fake_pw, r_wrong.content.decode("utf-8"))
                self.assertNotIn("wrong-password", r_wrong.content.decode("utf-8"))

                r_ok = admin_views.admin_login(
                    self._req(
                        "POST",
                        "/api/v1/admin/auth/login",
                        payload={"email": "ROOT@between.indevs.in", "password": fake_pw},
                    )
                )
                self.assertEqual(r_ok.status_code, 200)
                body = json.loads(r_ok.content)["data"]
                self.assertEqual(body["email"], "root@between.indevs.in")
                self.assertNotIn(fake_pw, r_ok.content.decode("utf-8"))
                decoded = jwt.decode(body["jwt_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
                self.assertEqual(decoded["role"], "super_admin")
                self.assertTrue(decoded["is_admin"])
