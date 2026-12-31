"""
Phase 3C.7 — Seeker Jobs API Security & Error Sanitization Tests
─────────────────────────────────────────────────────────────────
Covers the 5 seeker_jobs endpoints hardened in Phase 3C.7:
  - list_jobs
  - job_detail
  - save_job
  - get_saved_jobs
  - generate_cover_letter

Verifies:
1. Forced exceptions in all 5 endpoints return HTTP 500 with generic message
   ("An internal error occurred.") and never leak internal exception text
   ("SECRET_DB_PASSWORD_XYZ", "psycopg2", "traceback"), while logging
   sanitized context server-side (endpoint name + exception class).
2. Malformed IDs and invalid payloads return HTTP 400 cleanly (and unknown
   valid UUIDs return 404), never 500 or raw exception strings.
3. Unauthenticated requests return HTTP 401; wrong HTTP methods return 405.
4. Cross-seeker isolation: Seeker B cannot view or delete Seeker A's saved
   jobs, and applied/is_saved flags stay strictly scoped to the caller.
   Inactive/draft sessions cannot be newly bookmarked via POST (404), while
   DELETE remains allowed for previously saved inactive sessions.
5. Happy-path JSON response shapes and HTTP 200 status codes remain intact,
   and internal fields (min_match_score, is_below_min_score, tokens, other
   seeker emails) are never exposed.
6. GET endpoints (list_jobs, job_detail, get_saved_jobs) perform zero DB
   writes and dispatch zero emails.
7. generate_cover_letter handles None/non-dict resume_data cleanly and always
   uses request.seeker (ignoring any injected seeker_id field in body).

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails,
mocked LLM agent).
"""

import json
import sys
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.db import connections
from django.test import RequestFactory

from api.models import (
    Company,
    JobApplication,
    JobSeekerAccount,
    Notification,
    SavedJob,
    Session,
)
from api.views.seeker_auth import _make_seeker_token

# Stub only agents.interview_agent during import (matches existing Phase 3C tests).
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import seeker_jobs
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


_EXPECTED_JOB_KEYS = {
    "id",
    "job_title",
    "company_id",
    "company_name",
    "company_logo_path",
    "job_description",
    "full_description",
    "status",
    "rounds",
    "inferred_skills",
    "created_at",
    "match_score",
    "applied",
    "is_saved",
    "applicant_count",
    "salary_range",
    "location",
    "employment_type",
    "workplace_type",
}

_FORBIDDEN_FIELDS = (
    "min_match_score",
    "is_below_min_score",
    "token_hash",
    "access_token",
    "password_hash",
)


class Phase3C7SeekerApiSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Between AI",
            email="hiring@between.indevs.in",
            password_hash="hash_company_secret",
        )
        self.active_session = Session.objects.create(
            company=self.company,
            name="Backend Role Drive",
            job_title="Senior Backend Engineer",
            job_description="Location: Bengaluru\nSalary: 20-30 LPA\nType: Full-time\nBuild resilient APIs.",
            status="active",
            criteria={"min_match_score": 88, "is_below_min_score": False},
            inferred_skills=["Python", "Django", "PostgreSQL"],
            rounds=[{"order": 1, "name": "Screening", "round_type": "mcq"}],
        )
        self.draft_session = Session.objects.create(
            company=self.company,
            name="Internal Draft Role",
            job_title="Secret Staff Architect",
            job_description="Confidential unreleased role description.",
            status="draft",
            criteria={"min_match_score": 95},
            inferred_skills=["Rust"],
        )
        self.seeker_a = JobSeekerAccount.objects.create(
            full_name="Asha Patel",
            email="asha.secret@example.com",
            password_hash="hash_a_secret",
            skills=["Python", "Django"],
            resume_data={"total_experience_years": 3, "experience": [{"role": "Engineer"}]},
        )
        self.seeker_b = JobSeekerAccount.objects.create(
            full_name="Rohan Mehta",
            email="rohan.other@example.com",
            password_hash="hash_b_secret",
            skills=["Go"],
            resume_data={"total_experience_years": 1},
        )
        self.tok_a = _make_seeker_token(self.seeker_a)
        self.tok_b = _make_seeker_token(self.seeker_b)

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        SavedJob.objects.all().delete()
        JobApplication.objects.all().delete()
        Notification.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        Company.objects.all().delete()

    def _auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    # ── 1. Forced 500 exception sanitization ──────────────────────────────────

    def test_forced_exceptions_return_sanitized_500_all_five_endpoints(self):
        secret_msg = "psycopg2 OperationalError: SECRET_DB_PASSWORD_XYZ traceback line 42"

        # list_jobs
        with patch("api.views.seeker_jobs.Session.objects.filter", side_effect=RuntimeError(secret_msg)), \
             self.assertLogs("api.views.seeker_jobs", level="ERROR") as cm_list:
            resp = seeker_jobs.list_jobs(self.factory.get("/api/v1/seeker/jobs", **self._auth(self.tok_a)))
        self._assert_sanitized_500(resp, secret_msg, cm_list.records, "list_jobs")

        # job_detail
        with patch("api.views.seeker_jobs.Session.objects.filter", side_effect=RuntimeError(secret_msg)), \
             self.assertLogs("api.views.seeker_jobs", level="ERROR") as cm_detail:
            resp = seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{self.active_session.id}", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
        self._assert_sanitized_500(resp, secret_msg, cm_detail.records, "job_detail")

        # save_job (POST)
        with patch("api.views.seeker_jobs.Session.objects.get", side_effect=RuntimeError(secret_msg)), \
             self.assertLogs("api.views.seeker_jobs", level="ERROR") as cm_save:
            resp = seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
        self._assert_sanitized_500(resp, secret_msg, cm_save.records, "save_job")

        # get_saved_jobs
        with patch("api.views.seeker_jobs.SavedJob.objects.filter", side_effect=RuntimeError(secret_msg)), \
             self.assertLogs("api.views.seeker_jobs", level="ERROR") as cm_saved:
            resp = seeker_jobs.get_saved_jobs(
                self.factory.get("/api/v1/seeker/jobs/saved", **self._auth(self.tok_a))
            )
        self._assert_sanitized_500(resp, secret_msg, cm_saved.records, "get_saved_jobs")

        # generate_cover_letter
        mock_agent_cls = MagicMock()
        mock_agent_cls.return_value.generate_cover_letter.side_effect = RuntimeError(secret_msg)
        mock_mod = MagicMock(CoverLetterGeneratorAgent=mock_agent_cls)
        with patch.dict(sys.modules, {"agents.cover_letter_agent": mock_mod}), \
             self.assertLogs("api.views.seeker_jobs", level="ERROR") as cm_cl:
            resp = seeker_jobs.generate_cover_letter(
                self.factory.post(
                    "/api/v1/seeker/jobs/generate-cover-letter",
                    data=json.dumps({"job_title": "Engineer", "job_description": "Build APIs"}),
                    content_type="application/json",
                    **self._auth(self.tok_a),
                )
            )
        self._assert_sanitized_500(resp, secret_msg, cm_cl.records, "generate_cover_letter")

    def _assert_sanitized_500(self, resp, secret_msg, log_records, endpoint_name):
        self.assertEqual(resp.status_code, 500)
        body = resp.content.decode("utf-8")
        payload = json.loads(body)
        self.assertEqual(payload.get("success"), False)
        self.assertEqual(payload.get("error"), "An internal error occurred.")
        for forbidden in ("SECRET_DB_PASSWORD_XYZ", "psycopg2", "traceback", secret_msg, "Server error:"):
            self.assertNotIn(forbidden.lower(), body.lower())
        # Verify sanitized format message logged with exception class name (no raw secret in msg).
        self.assertTrue(len(log_records) >= 1)
        formatted_msg = log_records[0].getMessage()
        self.assertIn(endpoint_name, formatted_msg)
        self.assertIn("RuntimeError", formatted_msg)
        self.assertNotIn("SECRET_DB_PASSWORD_XYZ", formatted_msg)

    # ── 2. Invalid IDs & malformed payloads ───────────────────────────────────

    def test_invalid_ids_and_missing_resources(self):
        missing_uuid = str(uuid.uuid4())

        for bad_id in ("not-a-uuid", "12345", None):
            r_detail = seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{bad_id}", **self._auth(self.tok_a)),
                bad_id,
            )
            self.assertEqual(r_detail.status_code, 400)
            self.assertIn("Invalid job ID format", r_detail.content.decode("utf-8"))

            for method in ("post", "delete"):
                req = getattr(self.factory, method)(
                    f"/api/v1/seeker/jobs/{bad_id}/save", **self._auth(self.tok_a)
                )
                r_save = seeker_jobs.save_job(req, bad_id)
                self.assertEqual(r_save.status_code, 400)
                self.assertIn("Invalid job ID format", r_save.content.decode("utf-8"))

        # Unknown valid UUIDs return 404
        self.assertEqual(
            seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{missing_uuid}", **self._auth(self.tok_a)),
                missing_uuid,
            ).status_code,
            404,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{missing_uuid}/save", **self._auth(self.tok_a)),
                missing_uuid,
            ).status_code,
            404,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.delete(f"/api/v1/seeker/jobs/{missing_uuid}/save", **self._auth(self.tok_a)),
                missing_uuid,
            ).status_code,
            404,
        )

    def test_generate_cover_letter_invalid_payloads_return_400(self):
        bad_bodies = [
            (b"", "application/json"),
            (b"{not-json", "application/json"),
            (b"[]", "application/json"),
            (json.dumps({}), "application/json"),
            (json.dumps({"job_title": "   "}), "application/json"),
            (json.dumps({"job_title": 12345}), "application/json"),
            (json.dumps({"job_title": "Engineer", "job_description": 999}), "application/json"),
            (json.dumps({"job_title": "Engineer", "company_name": ["Acme"]}), "application/json"),
        ]
        for raw, ctype in bad_bodies:
            resp = seeker_jobs.generate_cover_letter(
                self.factory.post(
                    "/api/v1/seeker/jobs/generate-cover-letter",
                    data=raw,
                    content_type=ctype,
                    **self._auth(self.tok_a),
                )
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for body={raw!r}, got {resp.status_code}")

    # ── 3. Unauthenticated (401) and wrong HTTP method (405) ──────────────────

    def test_unauthenticated_requests_return_401(self):
        self.assertEqual(seeker_jobs.list_jobs(self.factory.get("/api/v1/seeker/jobs")).status_code, 401)
        self.assertEqual(
            seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{self.active_session.id}"),
                str(self.active_session.id),
            ).status_code,
            401,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}/save"),
                str(self.active_session.id),
            ).status_code,
            401,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.delete(f"/api/v1/seeker/jobs/{self.active_session.id}/save"),
                str(self.active_session.id),
            ).status_code,
            401,
        )
        self.assertEqual(
            seeker_jobs.get_saved_jobs(self.factory.get("/api/v1/seeker/jobs/saved")).status_code,
            401,
        )
        self.assertEqual(
            seeker_jobs.generate_cover_letter(
                self.factory.post(
                    "/api/v1/seeker/jobs/generate-cover-letter",
                    data=json.dumps({"job_title": "Engineer"}),
                    content_type="application/json",
                )
            ).status_code,
            401,
        )

    def test_disallowed_http_methods_return_405(self):
        self.assertEqual(
            seeker_jobs.list_jobs(self.factory.post("/api/v1/seeker/jobs", **self._auth(self.tok_a))).status_code,
            405,
        )
        self.assertEqual(
            seeker_jobs.job_detail(
                self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}", **self._auth(self.tok_a)),
                str(self.active_session.id),
            ).status_code,
            405,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.get(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
                str(self.active_session.id),
            ).status_code,
            405,
        )
        self.assertEqual(
            seeker_jobs.get_saved_jobs(
                self.factory.post("/api/v1/seeker/jobs/saved", **self._auth(self.tok_a))
            ).status_code,
            405,
        )
        self.assertEqual(
            seeker_jobs.generate_cover_letter(
                self.factory.get("/api/v1/seeker/jobs/generate-cover-letter", **self._auth(self.tok_a))
            ).status_code,
            405,
        )

    # ── 4. Cross-seeker isolation & inactive session guard ────────────────────

    def test_cross_seeker_isolation_and_draft_session_guard(self):
        # Seeker A saves active job and applies to it.
        r_save_a = seeker_jobs.save_job(
            self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
            str(self.active_session.id),
        )
        self.assertEqual(r_save_a.status_code, 200)
        JobApplication.objects.create(seeker=self.seeker_a, session=self.active_session, status="applied")

        # Seeker B cannot see Seeker A's saved job in get_saved_jobs.
        r_saved_b = seeker_jobs.get_saved_jobs(
            self.factory.get("/api/v1/seeker/jobs/saved", **self._auth(self.tok_b))
        )
        self.assertEqual(r_saved_b.status_code, 200)
        self.assertEqual(json.loads(r_saved_b.content)["data"]["jobs"], [])

        # Seeker B sees is_saved=False and applied=False in list_jobs and job_detail.
        r_list_b = seeker_jobs.list_jobs(self.factory.get("/api/v1/seeker/jobs", **self._auth(self.tok_b)))
        jobs_b = json.loads(r_list_b.content)["data"]["jobs"]
        self.assertEqual(len(jobs_b), 1)
        self.assertFalse(jobs_b[0]["is_saved"])
        self.assertFalse(jobs_b[0]["applied"])

        r_detail_b = seeker_jobs.job_detail(
            self.factory.get(f"/api/v1/seeker/jobs/{self.active_session.id}", **self._auth(self.tok_b)),
            str(self.active_session.id),
        )
        detail_b = json.loads(r_detail_b.content)["data"]
        self.assertFalse(detail_b["is_saved"])
        self.assertFalse(detail_b["applied"])
        self.assertNotIn(self.seeker_a.email, r_detail_b.content.decode("utf-8"))

        # Seeker B deleting the session from their saved list does NOT remove Seeker A's SavedJob.
        r_del_b = seeker_jobs.save_job(
            self.factory.delete(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_b)),
            str(self.active_session.id),
        )
        self.assertEqual(r_del_b.status_code, 200)
        self.assertTrue(SavedJob.objects.filter(seeker=self.seeker_a, session=self.active_session).exists())

        # Draft/inactive session cannot be retrieved in job_detail or newly saved via POST.
        self.assertEqual(
            seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{self.draft_session.id}", **self._auth(self.tok_a)),
                str(self.draft_session.id),
            ).status_code,
            404,
        )
        self.assertEqual(
            seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{self.draft_session.id}/save", **self._auth(self.tok_a)),
                str(self.draft_session.id),
            ).status_code,
            404,
        )
        self.assertFalse(SavedJob.objects.filter(seeker=self.seeker_a, session=self.draft_session).exists())

        # Previously saved session that later became non-active can still be unsaved via DELETE.
        SavedJob.objects.create(seeker=self.seeker_a, session=self.draft_session)
        r_unsave_draft = seeker_jobs.save_job(
            self.factory.delete(f"/api/v1/seeker/jobs/{self.draft_session.id}/save", **self._auth(self.tok_a)),
            str(self.draft_session.id),
        )
        self.assertEqual(r_unsave_draft.status_code, 200)
        self.assertEqual(json.loads(r_unsave_draft.content)["data"], {"saved": False})
        self.assertFalse(SavedJob.objects.filter(seeker=self.seeker_a, session=self.draft_session).exists())

    # ── 5. Happy-path contracts, no secret/internal leaks, zero GET writes ────

    def test_happy_path_contracts_and_zero_get_writes(self):
        with patch("api.services.email_service.send_email") as mock_mail:
            # list_jobs
            r_list = seeker_jobs.list_jobs(self.factory.get("/api/v1/seeker/jobs", **self._auth(self.tok_a)))
            self.assertEqual(r_list.status_code, 200)
            list_body = r_list.content.decode("utf-8")
            list_data = json.loads(list_body)["data"]
            self.assertEqual(set(list_data.keys()), {"jobs", "total", "page", "per_page", "total_pages"})
            self.assertEqual(list_data["total"], 1)
            self.assertEqual(set(list_data["jobs"][0].keys()), _EXPECTED_JOB_KEYS)
            self.assertEqual(list_data["jobs"][0]["id"], str(self.active_session.id))
            for forbidden in _FORBIDDEN_FIELDS:
                self.assertNotIn(forbidden, list_body)

            # save_job POST (create + idempotent repeat)
            r_save_1 = seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
            self.assertEqual(r_save_1.status_code, 200)
            self.assertEqual(json.loads(r_save_1.content)["data"], {"saved": True, "created": True})

            r_save_2 = seeker_jobs.save_job(
                self.factory.post(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
            self.assertEqual(r_save_2.status_code, 200)
            self.assertEqual(json.loads(r_save_2.content)["data"], {"saved": True, "created": False})

            # Snapshot DB counts before read-only GETs.
            counts_before = (
                SavedJob.objects.count(),
                JobApplication.objects.count(),
                Notification.objects.count(),
                Session.objects.count(),
            )

            # job_detail
            r_detail = seeker_jobs.job_detail(
                self.factory.get(f"/api/v1/seeker/jobs/{self.active_session.id}", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
            self.assertEqual(r_detail.status_code, 200)
            detail_body = r_detail.content.decode("utf-8")
            detail_data = json.loads(detail_body)["data"]
            self.assertEqual(set(detail_data.keys()), _EXPECTED_JOB_KEYS | {"skill_alignment"})
            self.assertEqual(set(detail_data["skill_alignment"].keys()), {"matched", "missing", "match_pct"})
            self.assertTrue(detail_data["is_saved"])
            for forbidden in _FORBIDDEN_FIELDS:
                self.assertNotIn(forbidden, detail_body)

            # get_saved_jobs
            r_saved = seeker_jobs.get_saved_jobs(
                self.factory.get("/api/v1/seeker/jobs/saved", **self._auth(self.tok_a))
            )
            self.assertEqual(r_saved.status_code, 200)
            saved_body = r_saved.content.decode("utf-8")
            saved_data = json.loads(saved_body)["data"]
            self.assertEqual(set(saved_data.keys()), {"jobs"})
            self.assertEqual(len(saved_data["jobs"]), 1)
            self.assertEqual(set(saved_data["jobs"][0].keys()), _EXPECTED_JOB_KEYS)
            self.assertTrue(saved_data["jobs"][0]["is_saved"])
            for forbidden in _FORBIDDEN_FIELDS:
                self.assertNotIn(forbidden, saved_body)

            # Verify zero DB writes and zero emails from GET endpoints.
            counts_after = (
                SavedJob.objects.count(),
                JobApplication.objects.count(),
                Notification.objects.count(),
                Session.objects.count(),
            )
            self.assertEqual(counts_before, counts_after)
            mock_mail.assert_not_called()

            # save_job DELETE
            r_unsave = seeker_jobs.save_job(
                self.factory.delete(f"/api/v1/seeker/jobs/{self.active_session.id}/save", **self._auth(self.tok_a)),
                str(self.active_session.id),
            )
            self.assertEqual(r_unsave.status_code, 200)
            self.assertEqual(json.loads(r_unsave.content)["data"], {"saved": False})

    def test_generate_cover_letter_happy_path_and_non_dict_resume_data(self):
        mock_instance = MagicMock()
        mock_instance.generate_cover_letter.return_value = "Dear Hiring Manager, I am excited to apply."
        mock_mod = MagicMock(CoverLetterGeneratorAgent=MagicMock(return_value=mock_instance))

        # Force non-dict resume_data via update to verify defensive guard.
        JobSeekerAccount.objects.filter(id=self.seeker_a.id).update(resume_data=[])

        with patch.dict(sys.modules, {"agents.cover_letter_agent": mock_mod}):
            resp = seeker_jobs.generate_cover_letter(
                self.factory.post(
                    "/api/v1/seeker/jobs/generate-cover-letter",
                    data=json.dumps({
                        "job_title": "Backend Engineer",
                        "job_description": "Django and PostgreSQL",
                        "company_name": "Acme Corp",
                        "seeker_id": str(self.seeker_b.id),  # must be ignored
                    }),
                    content_type="application/json",
                    **self._auth(self.tok_a),
                )
            )
        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        self.assertEqual(payload["success"], True)
        self.assertEqual(payload["data"], {"cover_letter": "Dear Hiring Manager, I am excited to apply."})

        call_kwargs = mock_instance.generate_cover_letter.call_args.kwargs
        self.assertEqual(call_kwargs["seeker_name"], self.seeker_a.full_name)
        self.assertEqual(call_kwargs["seeker_experience"], [])
        self.assertEqual(call_kwargs["company_name"], "Acme Corp")


if __name__ == "__main__":
    unittest.main()
