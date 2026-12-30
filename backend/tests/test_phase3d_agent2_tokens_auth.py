"""
Phase 3D Agent 2 — Legacy Token Compatibility & Assessment Authorization Tests
──────────────────────────────────────────────────────────────────────────────
Covers:
1. Legacy plaintext `token_hash IS NULL` fallback is disabled by default
   (`ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS` unset / false / 0 / settings False).
2. Explicit opt-in legacy fallback still cannot authenticate hashed rows
   (`token_hash IS NOT NULL`) or `hashed:` sentinel rows (even if
   `token_hash IS NULL`), and `override_settings(..., False)` overrides env.
3. Explicitly enabled legacy fallback enforces `hmac.compare_digest`,
   revocation, expiration, null expiry, and same-session integrity.
4. Strict token separation & binding:
   - `portal_assessment_launch` JWT rejected by `resolve_attempt_by_token` and
     `require_seeker_jwt`.
   - Raw invitation tokens and seeker auth JWTs rejected by
     `resolve_attempt_from_portal_launch_token`.
   - Portal launch JWT missing `exp` claim rejected (401 `invalid_token`).
   - `mint_portal_launch_token` enforces active unbanned `JobApplication`
     ownership and same-session binding.
5. Revoked, expired, cross-candidate, cross-session, and cross-attempt tokens
   rejected for both invitation tokens and portal launch JWTs.
6. Duplicate invitation issuance never leaks or overwrites prior raw token and
   preserves `token_hash`, `token_prefix`, and opaque `hashed:` sentinel.
7. Zero raw tokens, `token_hash`, `token_prefix`, or sentinel `access_token`
   values in `serialize_candidate_application` and `build_candidate_timeline`.

Runs strictly against isolated in-memory SQLite (zero Neon DB, zero emails).
"""

from datetime import timedelta
import hmac
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch
import uuid

from django.db import connection
from django.http import JsonResponse
from django.test import RequestFactory, override_settings
from django.utils import timezone
from jose import jwt

from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    ApplicantRoundAttempt,
    Candidate,
    CandidateStageEvent,
    Company,
    JobApplication,
    JobSeekerAccount,
    RecruitmentEmailLog,
    Session,
    SessionRound,
)
from api.services.assessment_invitation_service import (
    HASHED_SENTINEL_PREFIX,
    LEGACY_PLAINTEXT_TOKENS_SETTING,
    hash_invitation_token,
    is_legacy_plaintext_tokens_enabled,
    issue_round_invitation,
    resolve_attempt_by_token,
    revoke_invitation,
)
from api.services.candidate_experience_service import (
    PORTAL_LAUNCH_TOKEN_TYPE,
    build_candidate_timeline,
    mint_portal_launch_token,
    resolve_attempt_from_portal_launch_token,
    serialize_candidate_application,
)
from api.views.seeker_auth import _make_seeker_token, require_seeker_jwt

# Stub agents.interview_agent without evicting transitive imports.
_prev_interview_mod = sys.modules.get("agents.interview_agent")
sys.modules["agents.interview_agent"] = MagicMock()
try:
    from api.views import round_views
finally:
    if _prev_interview_mod is None:
        sys.modules.pop("agents.interview_agent", None)
    else:
        sys.modules["agents.interview_agent"] = _prev_interview_mod


class Phase3DAgent2TokensAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connections

        if connections["default"].vendor != "sqlite":
            raise unittest.SkipTest("Must run under isolated SQLite override.")
        cls.factory = RequestFactory()

    def setUp(self):
        self._clear_all()
        self.company = Company.objects.create(
            name="Between Auth Corp",
            email="auth-corp@example.com",
            password_hash="hash",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Auth Test Key",
            secret_key="sk_test_phase3d_agent2",
            public_key="pk_test_phase3d_agent2",
            is_active=True,
        )
        self.session_a = Session.objects.create(
            company=self.company,
            name="Session A",
            job_title="Backend Engineer",
            job_description="Build APIs",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude MCQ", "round_type": "mcq"},
                {"order": 2, "name": "Coding", "round_type": "coding"},
                {"order": 3, "name": "AI Interview", "round_type": "interview"},
            ],
        )
        self.session_b = Session.objects.create(
            company=self.company,
            name="Session B",
            job_title="Frontend Engineer",
            job_description="Build UI",
            status="active",
            rounds=[
                {"order": 1, "name": "Aptitude B", "round_type": "mcq"},
            ],
        )
        self.round_a1 = SessionRound.objects.create(
            session=self.session_a, round_type="mcq", round_number=1, name="Aptitude MCQ", passing_score=50
        )
        self.round_a2 = SessionRound.objects.create(
            session=self.session_a, round_type="coding", round_number=2, name="Coding", passing_score=50
        )
        self.round_a3 = SessionRound.objects.create(
            session=self.session_a, round_type="interview", round_number=3, name="AI Interview", passing_score=50
        )
        self.round_b1 = SessionRound.objects.create(
            session=self.session_b, round_type="mcq", round_number=1, name="Aptitude B", passing_score=50
        )

        self.seeker_a = JobSeekerAccount.objects.create(
            full_name="Asha Rao", email="asha@example.com", password_hash="hash"
        )
        self.seeker_b = JobSeekerAccount.objects.create(
            full_name="Vikram Sen", email="vikram@example.com", password_hash="hash"
        )
        self.candidate_a = Candidate.objects.create(
            session=self.session_a,
            seeker=self.seeker_a,
            name="Asha Rao",
            email="asha@example.com",
            normalized_email="asha@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        self.candidate_b = Candidate.objects.create(
            session=self.session_b,
            seeker=self.seeker_b,
            name="Vikram Sen",
            email="vikram@example.com",
            normalized_email="vikram@example.com",
            pipeline_stage="applied",
            status="new",
            current_round_index=1,
        )
        self.app_a = JobApplication.objects.create(
            seeker=self.seeker_a, session=self.session_a, candidate=self.candidate_a, status="applied"
        )
        self.app_b = JobApplication.objects.create(
            seeker=self.seeker_b, session=self.session_b, candidate=self.candidate_b, status="applied"
        )

    def tearDown(self):
        self._clear_all()

    def _clear_all(self):
        if connection.vendor != "sqlite":
            raise RuntimeError("Refusing to clear tables outside isolated SQLite.")
        RecruitmentEmailLog.objects.all().delete()
        with connection.cursor() as cursor:
            cursor.execute(f'DELETE FROM "{CandidateStageEvent._meta.db_table}"')
        ApplicantRoundAttempt.objects.all().delete()
        JobApplication.objects.all().delete()
        Candidate.objects.all().delete()
        SessionRound.objects.all().delete()
        Session.objects.all().delete()
        JobSeekerAccount.objects.all().delete()
        APIKey.objects.all().delete()
        Company.objects.all().delete()

    # ── 1. Legacy Plaintext Fallback Gate ────────────────────────────────────

    def test_legacy_fallback_disabled_by_default(self):
        legacy_tok = "legacy-plain-disabled-default"
        ApplicantRoundAttempt.objects.create(
            candidate=self.candidate_a,
            round=self.round_a1,
            access_token=legacy_tok,
            token_hash=None,
            token_expires_at=timezone.now() + timedelta(days=2),
            status="pending",
        )

        clean_env = dict(os.environ)
        clean_env.pop(LEGACY_PLAINTEXT_TOKENS_SETTING, None)
        with patch.dict(os.environ, clean_env, clear=True):
            self.assertFalse(is_legacy_plaintext_tokens_enabled())
            att, err = resolve_attempt_by_token(legacy_tok)
            self.assertIsNone(att)
            self.assertEqual(err[0], 401)
            self.assertEqual(err[1], "invalid_token")

        for falsy_val in ("", "false", "FALSE", "0", "no"):
            with patch.dict(os.environ, {LEGACY_PLAINTEXT_TOKENS_SETTING: falsy_val}, clear=False):
                self.assertFalse(is_legacy_plaintext_tokens_enabled())
                att, err = resolve_attempt_by_token(legacy_tok)
                self.assertIsNone(att)
                self.assertEqual(err[0], 401)
                self.assertEqual(err[1], "invalid_token")

        # Django settings explicit False overrides truthy env var.
        with patch.dict(os.environ, {LEGACY_PLAINTEXT_TOKENS_SETTING: "true"}, clear=False):
            with override_settings(ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=False):
                self.assertFalse(is_legacy_plaintext_tokens_enabled())
                att, err = resolve_attempt_by_token(legacy_tok)
                self.assertIsNone(att)
                self.assertEqual(err[0], 401)
                self.assertEqual(err[1], "invalid_token")

    def test_legacy_fallback_cannot_authenticate_hashed_or_sentinel_rows_even_when_enabled(self):
        # Row 1: properly hashed invitation
        hashed_att, raw_tok, _ = issue_round_invitation(self.candidate_a, self.round_a1)
        # Row 2: non-null token_hash with an arbitrary plaintext access_token
        hybrid_plain = "non-null-hash-plain-access"
        ApplicantRoundAttempt.objects.create(
            candidate=self.candidate_a,
            round=self.round_a2,
            access_token=hybrid_plain,
            token_hash=hash_invitation_token("different-raw-token"),
            token_expires_at=timezone.now() + timedelta(days=2),
            status="pending",
        )
        # Row 3: token_hash IS NULL but access_token uses `hashed:` sentinel prefix
        sentinel_tok = f"{HASHED_SENTINEL_PREFIX}abcd1234:deadbeef"
        ApplicantRoundAttempt.objects.create(
            candidate=self.candidate_a,
            round=self.round_a3,
            access_token=sentinel_tok,
            token_hash=None,
            token_expires_at=timezone.now() + timedelta(days=2),
            status="pending",
        )

        with override_settings(ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=True):
            self.assertTrue(is_legacy_plaintext_tokens_enabled())

            # Hashed row still authenticates strictly via raw token -> SHA-256 token_hash
            ok_att, ok_err = resolve_attempt_by_token(raw_tok)
            self.assertIsNone(ok_err)
            self.assertEqual(ok_att.id, hashed_att.id)

            # Hashed row sentinel CANNOT authenticate
            att, err = resolve_attempt_by_token(hashed_att.access_token)
            self.assertIsNone(att)
            self.assertEqual(err[0], 401)
            self.assertEqual(err[1], "invalid_token")

            # Row with token_hash IS NOT NULL CANNOT authenticate via access_token
            att, err = resolve_attempt_by_token(hybrid_plain)
            self.assertIsNone(att)
            self.assertEqual(err[0], 401)
            self.assertEqual(err[1], "invalid_token")

            # Row with `hashed:` sentinel CANNOT authenticate even if token_hash IS NULL
            att, err = resolve_attempt_by_token(sentinel_tok)
            self.assertIsNone(att)
            self.assertEqual(err[0], 401)
            self.assertEqual(err[1], "invalid_token")

    def test_legacy_fallback_when_enabled_uses_constant_time_and_enforces_checks(self):
        legacy_tok = "legacy-plain-enabled-ok"
        legacy = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate_a,
            round=self.round_a1,
            access_token=legacy_tok,
            token_hash=None,
            token_expires_at=timezone.now() + timedelta(days=2),
            status="pending",
        )

        with override_settings(ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=True):
            with patch(
                "api.services.assessment_invitation_service.hmac.compare_digest",
                wraps=hmac.compare_digest,
            ) as mock_cmp:
                ok_att, ok_err = resolve_attempt_by_token(legacy_tok)
                self.assertIsNone(ok_err)
                self.assertEqual(ok_att.id, legacy.id)
                self.assertTrue(mock_cmp.called)

            # Cross-session legacy attempt rejected (403 session_mismatch)
            cross_legacy = ApplicantRoundAttempt.objects.create(
                candidate=self.candidate_a,
                round=self.round_b1,
                access_token="legacy-cross-session-tok",
                token_hash=None,
                token_expires_at=timezone.now() + timedelta(days=2),
                status="pending",
            )
            cross_att, cross_err = resolve_attempt_by_token(cross_legacy.access_token)
            self.assertIsNone(cross_att)
            self.assertEqual(cross_err[0], 403)
            self.assertEqual(cross_err[1], "session_mismatch")

            # Expired legacy attempt rejected (401 token_expired)
            ApplicantRoundAttempt.objects.filter(id=legacy.id).update(
                token_expires_at=timezone.now() - timedelta(minutes=1)
            )
            exp_att, exp_err = resolve_attempt_by_token(legacy_tok)
            self.assertIsNone(exp_att)
            self.assertEqual(exp_err[0], 401)
            self.assertEqual(exp_err[1], "token_expired")

            # Revoked legacy attempt rejected (401 token_revoked)
            ApplicantRoundAttempt.objects.filter(id=legacy.id).update(
                token_expires_at=timezone.now() + timedelta(days=2)
            )
            revoke_invitation(legacy, "Migrated")
            rev_att, rev_err = resolve_attempt_by_token(legacy_tok)
            self.assertIsNone(rev_att)
            self.assertEqual(rev_err[0], 401)
            self.assertEqual(rev_err[1], "token_revoked")

    # ── 2. Strict Token Separation & Binding ─────────────────────────────────

    def test_strict_token_separation_between_invitation_portal_and_seeker_jwt(self):
        attempt, raw_invite, _ = issue_round_invitation(self.candidate_a, self.round_a1)
        portal_jwt, _ = mint_portal_launch_token(attempt, self.seeker_a)
        seeker_jwt = _make_seeker_token(self.seeker_a)

        # Portal launch JWT rejected by invitation token resolver (even with legacy gate on)
        with override_settings(ALLOW_LEGACY_PLAINTEXT_TEST_TOKENS=True):
            att, err = resolve_attempt_by_token(portal_jwt)
            self.assertIsNone(att)
            self.assertEqual(err[0], 401)
            self.assertEqual(err[1], "invalid_token")

            # Seeker auth JWT also rejected by invitation token resolver
            att_s, err_s = resolve_attempt_by_token(seeker_jwt)
            self.assertIsNone(att_s)
            self.assertEqual(err_s[0], 401)
            self.assertEqual(err_s[1], "invalid_token")

        # Portal launch JWT rejected by require_seeker_jwt
        @require_seeker_jwt
        def _seeker_only(request):
            return JsonResponse({"ok": True})

        req_portal = self.factory.get(
            "/api/v1/seeker/me",
            HTTP_AUTHORIZATION=f"Bearer {portal_jwt}",
        )
        self.assertEqual(_seeker_only(req_portal).status_code, 401)

        # Raw invitation token rejected by resolve_attempt_from_portal_launch_token
        inv_att, inv_err = resolve_attempt_from_portal_launch_token(raw_invite)
        self.assertIsNone(inv_att)
        self.assertEqual(inv_err[0], 401)
        self.assertEqual(inv_err[1], "invalid_token")

        # Seeker auth JWT rejected by resolve_attempt_from_portal_launch_token
        sk_att, sk_err = resolve_attempt_from_portal_launch_token(seeker_jwt)
        self.assertIsNone(sk_att)
        self.assertEqual(sk_err[0], 401)
        self.assertEqual(sk_err[1], "invalid_token")

        # Portal launch JWT missing `exp` claim rejected (401 invalid_token)
        no_exp_jwt = jwt.encode(
            {
                "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
                "attempt_id": str(attempt.id),
                "seeker_id": str(self.seeker_a.id),
                "session_id": str(self.session_a.id),
                "round_id": str(self.round_a1.id),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        ne_att, ne_err = resolve_attempt_from_portal_launch_token(no_exp_jwt)
        self.assertIsNone(ne_att)
        self.assertEqual(ne_err[0], 401)
        self.assertEqual(ne_err[1], "invalid_token")

        # Minting enforces active unbanned JobApplication ownership & session binding
        with self.assertRaises(ValueError):
            mint_portal_launch_token(attempt, self.seeker_b)

        self.seeker_a.is_banned = True
        self.seeker_a.save(update_fields=["is_banned"])
        with self.assertRaises(ValueError):
            mint_portal_launch_token(attempt, self.seeker_a)
        self.seeker_a.is_banned = False
        self.seeker_a.save(update_fields=["is_banned"])

        self.seeker_a.is_active = False
        self.seeker_a.save(update_fields=["is_active"])
        with self.assertRaises(ValueError):
            mint_portal_launch_token(attempt, self.seeker_a)
        self.seeker_a.is_active = True
        self.seeker_a.save(update_fields=["is_active"])

    def test_revoked_expired_cross_candidate_cross_session_cross_attempt_rejected(self):
        att_a1, raw_a1, _ = issue_round_invitation(self.candidate_a, self.round_a1)
        att_a2, _, _ = issue_round_invitation(self.candidate_a, self.round_a2)
        att_b1, _, _ = issue_round_invitation(self.candidate_b, self.round_b1)
        portal_a1, _ = mint_portal_launch_token(att_a1, self.seeker_a)
        now_ts = int(timezone.now().timestamp())

        # Cross-candidate claim (seeker_b claiming candidate_a's attempt) -> 401
        tok_cross_cand = jwt.encode(
            {
                "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
                "attempt_id": str(att_a1.id),
                "seeker_id": str(self.seeker_b.id),
                "session_id": str(self.session_a.id),
                "round_id": str(self.round_a1.id),
                "exp": now_ts + 900,
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertEqual(resolve_attempt_from_portal_launch_token(tok_cross_cand)[1][0], 401)

        # Cross-session claim -> 403 session_mismatch
        tok_cross_sess = jwt.encode(
            {
                "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
                "attempt_id": str(att_a1.id),
                "seeker_id": str(self.seeker_a.id),
                "session_id": str(self.session_b.id),
                "round_id": str(self.round_a1.id),
                "exp": now_ts + 900,
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        err_cs = resolve_attempt_from_portal_launch_token(tok_cross_sess)[1]
        self.assertEqual(err_cs[0], 403)
        self.assertEqual(err_cs[1], "session_mismatch")

        # Cross-attempt claim (att_a1 ID paired with round_a2 ID or att_b1 ID paired with seeker_a) -> 401
        tok_cross_round = jwt.encode(
            {
                "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
                "attempt_id": str(att_a1.id),
                "seeker_id": str(self.seeker_a.id),
                "session_id": str(self.session_a.id),
                "round_id": str(att_a2.round_id),
                "exp": now_ts + 900,
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertEqual(resolve_attempt_from_portal_launch_token(tok_cross_round)[1][0], 401)

        tok_cross_att = jwt.encode(
            {
                "token_type": PORTAL_LAUNCH_TOKEN_TYPE,
                "attempt_id": str(att_b1.id),
                "seeker_id": str(self.seeker_a.id),
                "session_id": str(self.session_b.id),
                "round_id": str(att_b1.round_id),
                "exp": now_ts + 900,
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        self.assertEqual(resolve_attempt_from_portal_launch_token(tok_cross_att)[1][0], 401)

        # Inactive seeker rejected post-mint -> 401
        self.seeker_a.is_active = False
        self.seeker_a.save(update_fields=["is_active"])
        self.assertEqual(resolve_attempt_from_portal_launch_token(portal_a1)[1][0], 401)
        self.seeker_a.is_active = True
        self.seeker_a.save(update_fields=["is_active"])

        # Expired invitation rejected for both invitation and portal JWT -> 401 token_expired
        ApplicantRoundAttempt.objects.filter(id=att_a1.id).update(
            token_expires_at=timezone.now() - timedelta(minutes=5)
        )
        self.assertEqual(resolve_attempt_by_token(raw_a1)[1][1], "token_expired")
        self.assertEqual(resolve_attempt_from_portal_launch_token(portal_a1)[1][1], "token_expired")

        # Revoked invitation rejected for both invitation and portal JWT -> 401 token_revoked
        ApplicantRoundAttempt.objects.filter(id=att_a1.id).update(
            token_expires_at=timezone.now() + timedelta(days=2)
        )
        revoke_invitation(att_a1, "Security revoke")
        self.assertEqual(resolve_attempt_by_token(raw_a1)[1][1], "token_revoked")
        self.assertEqual(resolve_attempt_from_portal_launch_token(portal_a1)[1][1], "token_revoked")

    # ── 3. Duplicate Issuance & Zero Payload Leakage ─────────────────────────

    def test_duplicate_invitation_issuance_never_leaks_or_overwrites_prior_token(self):
        # Cross-session issuance raises ValueError
        with self.assertRaises(ValueError):
            issue_round_invitation(self.candidate_a, self.round_b1)

        att1, raw1, created1 = issue_round_invitation(self.candidate_a, self.round_a1)
        self.assertTrue(created1)
        self.assertIsNotNone(raw1)
        self.assertEqual(att1.token_hash, hash_invitation_token(raw1))
        self.assertEqual(att1.token_prefix, raw1[:8])
        self.assertTrue(att1.access_token.startswith(HASHED_SENTINEL_PREFIX))
        self.assertNotIn(raw1, att1.access_token)

        orig_hash = att1.token_hash
        orig_prefix = att1.token_prefix
        orig_sentinel = att1.access_token

        att2, raw2, created2 = issue_round_invitation(self.candidate_a, self.round_a1)
        self.assertFalse(created2)
        self.assertIsNone(raw2)
        self.assertEqual(att2.id, att1.id)
        self.assertEqual(att2.token_hash, orig_hash)
        self.assertEqual(att2.token_prefix, orig_prefix)
        self.assertEqual(att2.access_token, orig_sentinel)

        # HTTP generate_test_links replay must also omit raw token and link
        replay = round_views.generate_test_links(
            self.factory.post(
                f"/api/v1/sessions/{self.session_a.id}/generate-test-links",
                data=json.dumps({"candidate_ids": [str(self.candidate_a.id)], "round_id": str(self.round_a1.id)}),
                content_type="application/json",
                HTTP_X_API_KEY=self.api_key.secret_key,
            ),
            str(self.session_a.id),
        )
        self.assertEqual(replay.status_code, 200)
        body = replay.content.decode("utf-8")
        self.assertNotIn(raw1, body)
        self.assertNotIn(orig_hash, body)
        self.assertNotIn(orig_sentinel, body)
        entry = json.loads(body)["data"][0]["links"][0]
        self.assertTrue(entry["already_issued"])
        self.assertNotIn("token", entry)
        self.assertNotIn("link", entry)
        self.assertEqual(entry["token_prefix"], orig_prefix)

    def test_zero_raw_tokens_in_candidate_serialization_and_timeline(self):
        att_hashed, raw_hashed, _ = issue_round_invitation(self.candidate_a, self.round_a1)
        att_legacy = ApplicantRoundAttempt.objects.create(
            candidate=self.candidate_a,
            round=self.round_a2,
            access_token="legacy-secret-token-never-leak-3d",
            token_hash=None,
            token_prefix="legacy-s",
            token_expires_at=timezone.now() + timedelta(days=2),
            status="in_progress",
            started_at=timezone.now(),
        )
        CandidateStageEvent.objects.create(
            candidate=self.candidate_a,
            from_stage="applied",
            to_stage="aptitude",
            changed_by="admin@example.com",
            actor_type="admin",
            reason=f"Should never leak {raw_hashed}",
            notes=f"Internal note {att_legacy.access_token}",
            metadata={"raw": raw_hashed},
        )
        RecruitmentEmailLog.objects.create(
            candidate=self.candidate_a,
            session=self.session_a,
            recipient_email=self.candidate_a.email,
            template_type="aptitude",
            template_slug="aptitude",
            subject=f"Invite {raw_hashed}",
            rendered_html=f"<a href='/test/entry?token={raw_hashed}'>Start</a>",
            status="sent",
            is_test_send=False,
        )

        attempts = [att_hashed, att_legacy]
        serialized = json.dumps(
            serialize_candidate_application(
                self.app_a,
                self.session_a,
                self.candidate_a,
                attempts,
                self.session_a.rounds,
                now=timezone.now(),
            )
        )
        timeline = json.dumps(
            build_candidate_timeline(
                self.app_a,
                self.candidate_a,
                attempts,
                now=timezone.now(),
            )
        )

        forbidden_values = (
            raw_hashed,
            att_hashed.token_hash,
            att_hashed.token_prefix,
            att_hashed.access_token,
            att_legacy.access_token,
            att_legacy.token_prefix,
            "token_hash",
            "token_prefix",
            "access_token",
            "/test/entry?token=",
        )
        for val in forbidden_values:
            self.assertNotIn(val, serialized)
            self.assertNotIn(val, timeline)
