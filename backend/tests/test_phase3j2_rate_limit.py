"""
Phase 3J.2 — Fail-closed rate limiting & API-key boundary regression tests.

Strictly isolated: runs on SQLite :memory: (or Django test DB) with fake Redis;
zero live DB, zero live Redis, zero network calls.
"""

import hashlib
import io
import json
import uuid
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.http import JsonResponse
from django.test import RequestFactory, TestCase
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import (
    JWT_ALGORITHM,
    JWT_SECRET,
    check_rate_limit,
    check_token_blacklist,
    rate_limit_ip,
    require_api_key,
    require_embed_or_api_key,
)
from api.models import APIKey, Company, DeveloperAccount, DeveloperAPIKey


def _make_fake_redis():
    counters = {}
    ttls = {}
    store = {}
    rc = MagicMock()
    rc._counters = counters
    rc._ttls = ttls
    rc._store = store

    def _incr(key):
        counters[key] = counters.get(key, 0) + 1
        return counters[key]

    def _decr(key):
        counters[key] = counters.get(key, 0) - 1
        return counters[key]

    def _expire(key, seconds):
        ttls[key] = seconds
        return True

    def _ttl(key):
        return ttls.get(key, -2)

    def _delete(key):
        existed = key in counters or key in store
        counters.pop(key, None)
        ttls.pop(key, None)
        store.pop(key, None)
        return 1 if existed else 0

    rc.incr.side_effect = _incr
    rc.decr.side_effect = _decr
    rc.expire.side_effect = _expire
    rc.ttl.side_effect = _ttl
    rc.delete.side_effect = _delete
    rc.exists.side_effect = lambda k: 1 if k in store else 0
    rc.get.side_effect = lambda k: store.get(k)
    rc.setex.side_effect = lambda k, _ttl, v: store.__setitem__(k, v) or True
    return rc


class Phase3J2RateLimitTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.fake_redis = _make_fake_redis()
        self._rp = patch.object(decorators, "redis_client", self.fake_redis)
        self._rp.start()
        self.addCleanup(self._rp.stop)

        self.company = Company.objects.create(
            name="P3J2 Recruiter Co",
            email=f"rec-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            email_verified=True,
            is_active=True,
            tier="free",
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="Main Key",
            secret_key=f"vish_live_p3j2_{uuid.uuid4().hex}",
            public_key=f"vish_pub_p3j2_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.dev = DeveloperAccount.objects.create(
            company_name="P3J2 Dev Co",
            email=f"dev-{uuid.uuid4().hex[:6]}@p3j2.example",
            password_hash="h",
            is_verified=True,
            tier="free",
        )
        self.dev_key = DeveloperAPIKey.objects.create(
            developer=self.dev,
            key_name="Dev Key",
            secret_key=f"vish_live_dev_p3j2_{uuid.uuid4().hex}",
            public_key=f"vish_pub_dev_p3j2_{uuid.uuid4().hex}",
            environment="production",
            is_active=True,
        )

    def _rec_jwt(self, company=None):
        c = company or self.company
        return jwt.encode(
            {
                "company_id": str(c.id),
                "email": c.email,
                "exp": timezone.now() + timedelta(hours=1),
            },
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )

    # ── 1. rate_limit_ip ─────────────────────────────────────────────────────

    def test_01_rate_limit_ip_normal_allow_and_429(self):
        calls = []

        @rate_limit_ip(2, 60, "test_action")
        def _view(request):
            calls.append(1)
            return JsonResponse({"success": True})

        req = lambda: self.factory.post("/test", REMOTE_ADDR="203.0.113.10")
        r1 = _view(req())
        r2 = _view(req())
        r3 = _view(req())

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r3.status_code, 429)
        self.assertEqual(len(calls), 2)
        payload = json.loads(r3.content)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["data"]["action"], "test_action")
        self.assertEqual(payload["data"]["retry_after_seconds"], 60)
        self.assertIn("ip_limit:test_action:203.0.113.10", self.fake_redis._counters)

    def test_02_rate_limit_ip_redis_none_fails_closed_503(self):
        called = False

        @rate_limit_ip(5, 60, "login")
        def _view(request):
            nonlocal called
            called = True
            return JsonResponse({"success": True})

        with patch.object(decorators, "redis_client", None), \
             self.assertLogs("api.decorators", level="ERROR") as cm:
            resp = _view(self.factory.post("/login", REMOTE_ADDR="203.0.113.11"))

        self.assertFalse(called)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            json.loads(resp.content),
            {
                "success": False,
                "data": None,
                "error": "Rate limiting service temporarily unavailable.",
            },
        )
        self.assertIn("IP rate limit store unavailable", "\n".join(cm.output))

    def test_03_rate_limit_ip_incr_error_fails_closed_and_sanitized(self):
        secret_msg = "redis://super-secret-pass@internal-redis.local:6379/0"
        called = False
        stdout_buf = io.StringIO()

        @rate_limit_ip(5, 60, "otp_send")
        def _view(request):
            nonlocal called
            called = True
            return JsonResponse({"success": True})

        self.fake_redis.incr.side_effect = ConnectionError(secret_msg)
        with redirect_stdout(stdout_buf), \
             self.assertLogs("api.decorators", level="ERROR") as cm:
            resp = _view(self.factory.post("/otp", REMOTE_ADDR="203.0.113.12"))

        self.assertFalse(called)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            json.loads(resp.content),
            {
                "success": False,
                "data": None,
                "error": "Rate limiting service temporarily unavailable.",
            },
        )
        self.assertNotIn(secret_msg, resp.content.decode("utf-8"))
        self.assertNotIn("internal-redis.local", stdout_buf.getvalue())
        self.assertNotIn("super-secret-pass", stdout_buf.getvalue())
        joined_logs = "\n".join(cm.output)
        self.assertIn("IP rate limit store unavailable (ConnectionError)", joined_logs)
        self.assertNotIn(secret_msg, joined_logs)
        self.assertNotIn("internal-redis.local", joined_logs)

    def test_04_rate_limit_ip_expire_error_cleans_up_without_masking_503(self):
        exp_secret = "expire-secret-host:6379"
        del_secret = "delete-secret-host:6379"
        called = False
        stdout_buf = io.StringIO()

        @rate_limit_ip(5, 0, "pw_reset")
        def _view(request):
            nonlocal called
            called = True
            return JsonResponse({"success": True})

        self.fake_redis.expire.side_effect = RuntimeError(exp_secret)
        self.fake_redis.delete.side_effect = RuntimeError(del_secret)
        with redirect_stdout(stdout_buf), \
             self.assertLogs("api.decorators", level="ERROR") as cm:
            resp = _view(self.factory.post("/reset", REMOTE_ADDR="203.0.113.13"))

        self.assertFalse(called)
        self.assertEqual(resp.status_code, 503)
        self.fake_redis.expire.assert_called_once_with("ip_limit:pw_reset:203.0.113.13", 1)
        self.fake_redis.delete.assert_called_once_with("ip_limit:pw_reset:203.0.113.13")
        body = resp.content.decode("utf-8")
        self.assertNotIn(exp_secret, body)
        self.assertNotIn(del_secret, body)
        self.assertEqual(stdout_buf.getvalue(), "")
        joined_logs = "\n".join(cm.output)
        self.assertIn("RuntimeError", joined_logs)
        self.assertNotIn(exp_secret, joined_logs)
        self.assertNotIn(del_secret, joined_logs)

    def test_05_rate_limit_ip_ttl_error_and_nonpositive_ttl_fallback_on_429(self):
        ttl_secret = "ttl-secret-host:6379"

        @rate_limit_ip(1, 45, "ticket_lookup")
        def _view(request):
            return JsonResponse({"success": True})

        req = lambda: self.factory.get("/lookup", REMOTE_ADDR="203.0.113.14")
        self.assertEqual(_view(req()).status_code, 200)

        self.fake_redis.ttl.side_effect = ConnectionError(ttl_secret)
        with self.assertLogs("api.decorators", level="WARNING") as cm:
            resp_err = _view(req())
        self.assertEqual(resp_err.status_code, 429)
        self.assertEqual(json.loads(resp_err.content)["data"]["retry_after_seconds"], 45)
        self.assertNotIn(ttl_secret, resp_err.content.decode("utf-8"))
        self.assertNotIn(ttl_secret, "\n".join(cm.output))

        for bad_ttl in (-1, -2, 0, True, "bad"):
            with self.subTest(bad_ttl=bad_ttl):
                self.fake_redis.ttl.side_effect = None
                self.fake_redis.ttl.return_value = bad_ttl
                resp_bad = _view(req())
                self.assertEqual(resp_bad.status_code, 429)
                self.assertEqual(json.loads(resp_bad.content)["data"]["retry_after_seconds"], 45)

    def test_06_rate_limit_ip_xff_parsing_and_key_hygiene(self):
        @rate_limit_ip(10, 60, "hygiene")
        def _view(request):
            return JsonResponse({"success": True})

        # Whitespace + leading comma in XFF falls back to REMOTE_ADDR
        r1 = self.factory.get("/h", HTTP_X_FORWARDED_FOR="  , 198.51.100.5", REMOTE_ADDR=" 198.51.100.9 ")
        self.assertEqual(_view(r1).status_code, 200)
        self.assertIn("ip_limit:hygiene:198.51.100.9", self.fake_redis._counters)

        # Missing XFF and REMOTE_ADDR -> "unknown"
        r2 = self.factory.get("/h")
        r2.META.pop("REMOTE_ADDR", None)
        self.assertEqual(_view(r2).status_code, 200)
        self.assertIn("ip_limit:hygiene:unknown", self.fake_redis._counters)

        # Normal first XFF entry stripped
        r3 = self.factory.get("/h", HTTP_X_FORWARDED_FOR=" 192.0.2.7 , 10.0.0.1 ", REMOTE_ADDR="127.0.0.1")
        self.assertEqual(_view(r3).status_code, 200)
        self.assertIn("ip_limit:hygiene:192.0.2.7", self.fake_redis._counters)

        # Control character / oversized IP gets SHA-256 hashed in key
        dirty_ip = "192.0.2.8\r\nINJECT"
        expected_hash = hashlib.sha256(dirty_ip.encode("utf-8")).hexdigest()
        r4 = self.factory.get("/h", HTTP_X_FORWARDED_FOR=dirty_ip)
        self.assertEqual(_view(r4).status_code, 200)
        self.assertIn(f"ip_limit:hygiene:{expected_hash}", self.fake_redis._counters)

    # ── 2. check_rate_limit & check_token_blacklist ──────────────────────────

    def test_07_check_rate_limit_and_blacklist_redis_none_return_503(self):
        @check_rate_limit("chat")
        def _view(request):
            return JsonResponse({"success": True})

        with patch.object(decorators, "redis_client", None):
            blocked, bl_resp = check_token_blacklist("some-jwt")
            self.assertTrue(blocked)
            self.assertEqual(bl_resp.status_code, 503)

            r_key = self.factory.post("/api/v1/chat")
            self.company._api_key_obj = self.api_key
            r_key.company = self.company
            resp_key = _view(r_key)
            self.assertEqual(resp_key.status_code, 503)
            self.assertEqual(
                json.loads(resp_key.content)["error"],
                "Rate limiting service temporarily unavailable.",
            )

            r_acct = self.factory.post("/api/v1/chat")
            self.company._api_key_obj = None
            r_acct.company = self.company
            resp_acct = _view(r_acct)
            self.assertEqual(resp_acct.status_code, 503)

    def test_08_check_rate_limit_none_api_key_with_header_or_query_fails_closed_401(self):
        called = False

        @check_rate_limit("parse")
        def _view(request):
            nonlocal called
            called = True
            return JsonResponse({"success": True})

        self.company._api_key_obj = None
        r_hdr = self.factory.post("/api/v1/parse", HTTP_X_API_KEY="some-supplied-key")
        r_hdr.company = self.company
        self.assertEqual(_view(r_hdr).status_code, 401)

        r_qry = self.factory.post("/api/v1/parse?x_api_key=some-query-key")
        r_qry.company = self.company
        self.assertEqual(_view(r_qry).status_code, 401)
        self.assertFalse(called)

    def test_09_check_rate_limit_jwt_without_api_key_uses_account_key_and_hits_429(self):
        @require_api_key
        @check_rate_limit("chat")
        def _view(request):
            return JsonResponse({"success": True})

        # Remove active API key so JWT auth sets company._api_key_obj = None
        APIKey.objects.filter(company=self.company).update(is_active=False)
        token = self._rec_jwt()
        year_month = datetime.now().strftime("%Y-%m")
        acct_key = f"rl:acct:{self.company.id}:{year_month}:chat"

        # Free tier chat limit is 20 -> requests 1..20 succeed, 21 returns 429
        for _ in range(20):
            req = self.factory.post("/api/v1/chat", HTTP_AUTHORIZATION=f"Bearer  {token} ")
            resp = _view(req)
            self.assertEqual(resp.status_code, 200)

        self.assertEqual(self.fake_redis._counters.get(acct_key), 20)
        resp_21 = _view(self.factory.post("/api/v1/chat", HTTP_AUTHORIZATION=f"Bearer {token}"))
        self.assertEqual(resp_21.status_code, 429)
        self.assertEqual(self.fake_redis._counters.get(acct_key), 20)

    def test_10_check_rate_limit_malformed_api_key_and_missing_company_id_return_401(self):
        called = False

        @check_rate_limit("parse")
        def _view(request):
            nonlocal called
            called = True
            return JsonResponse({"success": True})

        # request.company is None
        r_none = self.factory.post("/api/v1/parse")
        r_none.company = None
        self.assertEqual(_view(r_none).status_code, 401)

        # Malformed api_key objects
        bad_keys = [
            SimpleNamespace(),  # missing secret_key
            SimpleNamespace(secret_key=None),
            SimpleNamespace(secret_key=""),
            SimpleNamespace(secret_key="   "),
            SimpleNamespace(secret_key=" vish_live_padded "),
            SimpleNamespace(secret_key=12345),
            SimpleNamespace(secret_key="vish_live_bad\r\nkey"),
        ]
        for bad_key in bad_keys:
            with self.subTest(bad_key=bad_key):
                r = self.factory.post("/api/v1/parse")
                r.company = SimpleNamespace(id=self.company.id, tier="free", _api_key_obj=bad_key)
                self.assertEqual(_view(r).status_code, 401)

        # Missing / invalid company.id when _api_key_obj is None
        for bad_id in (None, "", "   ", True, ["bad"], "bad\nid"):
            with self.subTest(bad_id=bad_id):
                r = self.factory.post("/api/v1/parse")
                r.company = SimpleNamespace(id=bad_id, tier="free", _api_key_obj=None)
                self.assertEqual(_view(r).status_code, 401)

        self.assertFalse(called)

    def test_11_check_rate_limit_preserves_api_key_and_embed_key_formats(self):
        @check_rate_limit("parse")
        def _view(request):
            return JsonResponse({"success": True})

        year_month = datetime.now().strftime("%Y-%m")

        r_api = self.factory.post("/api/v1/parse")
        self.company._api_key_obj = self.api_key
        r_api.company = self.company
        self.assertEqual(_view(r_api).status_code, 200)
        self.assertEqual(self.fake_redis._counters.get(f"rl:{self.api_key.secret_key}:{year_month}:parse"), 1)

        embed_id = uuid.uuid4()
        r_embed = self.factory.post("/api/v1/parse")
        r_embed.company = SimpleNamespace(
            id=None,
            tier="business",
            name="Embed Co",
            email="embed@p3j2.example",
            _api_key_obj=SimpleNamespace(secret_key=f"embed:{embed_id}", environment="production"),
        )
        self.assertEqual(_view(r_embed).status_code, 200)
        self.assertEqual(self.fake_redis._counters.get(f"rl:embed:{embed_id}:{year_month}:parse"), 1)

    # ── 3. public_key strictly rejected ──────────────────────────────────────

    def test_12_public_key_rejected_on_all_api_key_decorators(self):
        @require_api_key
        def _v_api(request):
            return JsonResponse({"success": True})

        @require_embed_or_api_key
        def _v_embed(request):
            return JsonResponse({"success": True})

        @check_rate_limit("parse")
        def _v_rl(request):
            return JsonResponse({"success": True})

        for pub_key in (self.api_key.public_key, self.dev_key.public_key):
            for fn in (_v_api, _v_embed, _v_rl):
                with self.subTest(pub_key=pub_key, fn=fn.__name__):
                    r_hdr = self.factory.post("/api/v1/parse", HTTP_X_API_KEY=pub_key)
                    r_qry = self.factory.post(f"/api/v1/parse?x_api_key={pub_key}")
                    self.assertEqual(fn(r_hdr).status_code, 401)
                    self.assertEqual(fn(r_qry).status_code, 401)
