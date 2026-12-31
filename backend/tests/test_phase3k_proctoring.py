"""
Phase 3K — Continuous Proctoring, Evidence Storage & Admin Review Tests
───────────────────────────────────────────────────────────────────────
Runs strictly locally on SQLite :memory: with InMemoryProctoringStorage and
fake Redis. Zero live Neon, Redis, R2, email, SMS, or physical webcam/mic.
"""

from datetime import timedelta
import json
import os
import tempfile
import time
import uuid
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from jose import jwt

from api import decorators
from api.decorators import JWT_ALGORITHM, JWT_SECRET
from api.models import (
    APIKey,
    AdminAuditLog,
    ApplicantRoundAttempt,
    Candidate,
    Company,
    ProctoringConsent,
    ProctoringEvent,
    ProctoringLocationSample,
    ProctoringRecording,
    ProctoringRecordingChunk,
    ProctoringReview,
    Session,
    SessionRound,
)
from api.services import assessment_invitation_service, proctoring_retention, proctoring_storage

WEBM_BYTES = b"\x1a\x45\xdf\xa3" + b"\x01\x02\x03\x04" * 16
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
OGG_BYTES = b"OggS\x00\x02" + b"\x00" * 32
WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24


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
    return rc


@override_settings(
    ROOT_URLCONF="vishleshan_backend.urls",
    ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
    SECURE_SSL_REDIRECT=False,
    PROCTORING_MAX_CHUNK_BYTES=4096,
    PROCTORING_DEFAULT_RETENTION_DAYS=30,
    PROCTORING_SIGNED_URL_TTL_SECONDS=600,
)
class Phase3KContinuousProctoringTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert connections["default"].vendor == "sqlite"
        cls.client = Client()

    def setUp(self):
        self.fake_redis = _make_fake_redis()
        self.mem_storage = proctoring_storage.InMemoryProctoringStorage()
        for p in (
            patch.object(decorators, "redis_client", self.fake_redis),
            patch("api.services.proctoring_session_service.get_proctoring_storage", return_value=self.mem_storage),
            patch("api.views.admin_proctoring.get_proctoring_storage", return_value=self.mem_storage),
            patch("api.services.proctoring_retention.get_proctoring_storage", return_value=self.mem_storage),
        ):
            p.start()
            self.addCleanup(p.stop)

        self.company = Company.objects.create(
            name="P3K Corp",
            email=f"p3k-{uuid.uuid4().hex[:6]}@example.test",
            password_hash="h",
            email_verified=True,
        )
        self.api_key = APIKey.objects.create(
            company=self.company,
            key_name="P3K",
            secret_key=f"vish_live_p3k_{uuid.uuid4().hex}",
            public_key=f"vish_pub_p3k_{uuid.uuid4().hex}",
            is_active=True,
        )
        self.session = Session.objects.create(
            company=self.company,
            name="P3K Hiring",
            job_title="Full Stack Intern",
            job_description="Build software",
            status="active",
        )
        self.round_mcq = SessionRound.objects.create(
            session=self.session,
            round_number=1,
            round_type="mcq",
            name="Aptitude Test",
            time_limit_minutes=30,
        )
        self.cand_a = Candidate.objects.create(
            session=self.session,
            name="Alice Candidate",
            email=f"alice-{uuid.uuid4().hex[:6]}@example.test",
            normalized_email=f"alice-{uuid.uuid4().hex[:6]}@example.test",
            pipeline_stage="aptitude",
        )
        self.cand_b = Candidate.objects.create(
            session=self.session,
            name="Bob Candidate",
            email=f"bob-{uuid.uuid4().hex[:6]}@example.test",
            normalized_email=f"bob-{uuid.uuid4().hex[:6]}@example.test",
            pipeline_stage="aptitude",
        )
        self.att_a, self.raw_tok_a, _ = assessment_invitation_service.issue_round_invitation(
            self.cand_a, self.round_mcq, expires_in_days=1
        )
        self.att_b, self.raw_tok_b, _ = assessment_invitation_service.issue_round_invitation(
            self.cand_b, self.round_mcq, expires_in_days=1
        )

    def tearDown(self):
        for m in (
            ProctoringReview,
            ProctoringEvent,
            ProctoringLocationSample,
            ProctoringRecordingChunk,
            ProctoringRecording,
            ProctoringConsent,
            AdminAuditLog,
            ApplicantRoundAttempt,
            Candidate,
            SessionRound,
            Session,
            APIKey,
            Company,
        ):
            m.objects.all().delete()

    def _admin_hdr(self, role="reviewer", email="rev@between.test"):
        tok = jwt.encode(
            {"is_admin": True, "role": role, "email": email, "exp": timezone.now() + timedelta(hours=1)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

    def _cand_hdr(self, tok=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {tok or self.raw_tok_a}"}

    def _post_json(self, url, payload, headers):
        return self.client.post(url, data=json.dumps(payload), content_type="application/json", **headers)

    def _grant_consents(self, tok=None, cam=True, mic=True, loc=True):
        return self._post_json(
            "/api/v1/test/proctoring/consent",
            {
                "consent_camera": cam,
                "consent_microphone": mic,
                "consent_location": loc,
                "consent_recording": cam or mic,
            },
            self._cand_hdr(tok),
        )

    def _upload_chunk(self, tok, media_kind, idx, raw_bytes, mime, idem_key, extra=None):
        ext = ".webm" if "webm" in mime else (".ogg" if "ogg" in mime else ".mp4")
        f = SimpleUploadedFile(f"{media_kind}_{idx}{ext}", raw_bytes, content_type=mime)
        data = {
            "media_kind": media_kind,
            "chunk_index": str(idx),
            "mime_type": mime,
            "idempotency_key": idem_key,
            "sha256_checksum": proctoring_storage.compute_sha256(raw_bytes),
            "duration_ms": "30000",
            "file": f,
            **(extra or {}),
        }
        return self.client.post("/api/v1/test/proctoring/chunks", data=data, **self._cand_hdr(tok))

    def test_01_consent_required_and_separate_camera_mic_location(self):
        # Unauth rejected
        self.assertEqual(self._post_json("/api/v1/test/proctoring/session/init", {}, {}).status_code, 401)
        # Missing consent blocks init
        self.assertEqual(self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr()).status_code, 403)

        # Camera-only consent cannot init when mic + GPS required
        self.assertEqual(self._grant_consents(cam=True, mic=False, loc=False).status_code, 201)
        r_partial = self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self.assertEqual(r_partial.status_code, 403)

        # Grant mic + loc -> init & start succeed; R2 stays honestly unverified
        self.assertEqual(self._grant_consents(cam=True, mic=True, loc=True).status_code, 201)
        r_init = self._post_json(
            "/api/v1/test/proctoring/session/init",
            {"browser_info": {"user_agent": "TestBrowser", "media_recorder_supported": True}},
            self._cand_hdr(),
        )
        self.assertEqual(r_init.status_code, 200)
        init_data = json.loads(r_init.content)["data"]
        self.assertEqual(init_data["storage"]["verified_live"], False)
        self.assertNotIn("object_prefix", json.dumps(init_data))

        r_start = self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())
        self.assertEqual(r_start.status_code, 200)
        self.assertEqual(json.loads(r_start.content)["data"]["session_state"], "active")

        # Separate media consent check: grant camera only on cand_b with optional round policy
        self.round_mcq.proctoring_policy = {"require_camera": True, "require_microphone": False, "location_mode": "off"}
        self.round_mcq.save(update_fields=["proctoring_policy"])
        self.assertEqual(self._grant_consents(self.raw_tok_b, cam=True, mic=False, loc=False).status_code, 201)
        self.assertEqual(self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr(self.raw_tok_b)).status_code, 200)
        self.assertEqual(self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr(self.raw_tok_b)).status_code, 200)
        # Video allowed, audio blocked without microphone consent
        self.assertEqual(
            self._upload_chunk(self.raw_tok_b, "video", 0, WEBM_BYTES, "video/webm", "vb-0").status_code,
            201,
        )
        self.assertEqual(
            self._upload_chunk(self.raw_tok_b, "audio", 0, OGG_BYTES, "audio/ogg", "ab-0").status_code,
            403,
        )

    def test_02_chunk_validation_idempotency_ownership_gaps_and_expiry(self):
        self._grant_consents()
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())

        # Invalid container disguised as video/webm -> 400
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "video", 0, b"<html>xss</html>", "video/webm", "bad-html").status_code,
            400,
        )
        # Audio OGG claiming video/webm -> 400
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "video", 0, OGG_BYTES, "video/webm", "bad-ogg").status_code,
            400,
        )
        # Oversized chunk (>4096 in override_settings) -> 413
        big_webm = WEBM_BYTES + b"\x00" * 5000
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "video", 0, big_webm, "video/webm", "too-big").status_code,
            413,
        )
        # SHA-256 mismatch -> 400
        r_sha = self._upload_chunk(
            self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "bad-sha",
            extra={"sha256_checksum": "0" * 64},
        )
        self.assertEqual(r_sha.status_code, 400)

        # Valid video chunk 0 + client-supplied forged object_key/candidate_id ignored
        r_ok0 = self._upload_chunk(
            self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm;codecs=vp8", "va-0",
            extra={"object_key": "../../etc/passwd", "candidate_id": str(self.cand_b.id)},
        )
        self.assertEqual(r_ok0.status_code, 201)
        chunk0 = ProctoringRecordingChunk.objects.get(idempotency_key="va-0")
        self.assertEqual(chunk0.recording.attempt_id, self.att_a.id)
        self.assertTrue(chunk0.object_key.startswith("proctoring/"))
        self.assertNotIn("..", chunk0.object_key)

        # Duplicate idempotency replay -> 200
        r_rep = self._upload_chunk(self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "va-0")
        self.assertEqual(r_rep.status_code, 200)
        self.assertTrue(json.loads(r_rep.content)["data"]["replayed"])

        # Cross-candidate idempotency key hijacking -> 409
        self._grant_consents(self.raw_tok_b)
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr(self.raw_tok_b))
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr(self.raw_tok_b))
        self.assertEqual(
            self._upload_chunk(self.raw_tok_b, "video", 0, WEBM_BYTES, "video/webm", "va-0").status_code,
            409,
        )

        # Upload video chunk 2 (leaving gap at 1) + audio chunk 0
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "video", 2, WEBM_BYTES, "video/webm", "va-2").status_code,
            201,
        )
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "audio", 0, OGG_BYTES, "audio/ogg;codecs=opus", "aa-0").status_code,
            201,
        )

        # Complete session with gap -> MUST be marked incomplete (NOT blindly completed!)
        r_done = self._post_json("/api/v1/test/proctoring/session/complete", {"reason": "submitted"}, self._cand_hdr())
        self.assertEqual(r_done.status_code, 200)
        done_data = json.loads(r_done.content)["data"]
        self.assertEqual(done_data["session_state"], "incomplete")
        self.assertEqual(done_data["recording_status"], "incomplete")
        self.assertGreaterEqual(done_data["chunks"]["gap_count"], 1)

        # Candidate status hides internal notes / coords / object keys
        r_status = self.client.get("/api/v1/test/proctoring/session/status", **self._cand_hdr())
        self.assertEqual(r_status.status_code, 200)
        raw_status = r_status.content.decode("utf-8")
        self.assertNotIn("object_key", raw_status)
        self.assertNotIn("internal_notes", raw_status)
        self.assertNotIn("latitude", raw_status)

        # Expired attempt deadline blocks uploads -> 403 deadline_exceeded
        self.att_b.deadline_at = timezone.now() - timedelta(minutes=10)
        self.att_b.save(update_fields=["deadline_at"])
        r_exp = self._upload_chunk(self.raw_tok_b, "video", 1, WEBM_BYTES, "video/webm", "vb-exp")
        self.assertEqual(r_exp.status_code, 403)
        self.assertEqual(json.loads(r_exp.content).get("data", {}).get("code"), "deadline_exceeded")

    def test_03_gps_samples_validation_withdrawal_and_events(self):
        self._grant_consents()
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())

        now_ms = int(time.time() * 1000)
        # Invalid coords / zero accuracy / stale rejected
        for bad in (
            {"latitude": 0, "longitude": 0, "accuracy": 20, "captured_at": now_ms},
            {"latitude": 99, "longitude": 72, "accuracy": 20, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 0, "captured_at": now_ms},
            {"latitude": 23.0, "longitude": 72.5, "accuracy": 25, "captured_at": now_ms - 300_000},
        ):
            self.assertEqual(
                self._post_json("/api/v1/test/proctoring/location/samples", bad, self._cand_hdr()).status_code,
                400,
            )

        # Valid initial + second sample -> drift computed, no coords echoed to candidate
        r1 = self._post_json(
            "/api/v1/test/proctoring/location/samples",
            {"latitude": 23.0225, "longitude": 72.5714, "accuracy": 35, "captured_at": now_ms, "idempotency_key": "loc-1"},
            self._cand_hdr(),
        )
        self.assertEqual(r1.status_code, 201)
        self.assertNotIn("23.022", r1.content.decode("utf-8"))

        # Record location denied neutral event
        r_ev = self._post_json(
            "/api/v1/test/proctoring/events",
            {"event_type": "location_permission_denied", "severity": "medium", "details": {"reason": "denied", "latitude": 23.02}},
            self._cand_hdr(),
        )
        self.assertEqual(r_ev.status_code, 201)
        ev = ProctoringEvent.objects.get(attempt=self.att_a, event_type="location_permission_denied")
        self.assertNotIn("latitude", ev.details)

        # Withdraw consent blocks further uploads/samples
        r_wd = self._post_json("/api/v1/test/proctoring/consent", {"withdraw": True, "accommodation_note": "Opt out"}, self._cand_hdr())
        self.assertEqual(r_wd.status_code, 200)
        self.assertEqual(
            self._post_json(
                "/api/v1/test/proctoring/location/samples",
                {"latitude": 23.023, "longitude": 72.572, "accuracy": 30, "captured_at": now_ms, "idempotency_key": "loc-2"},
                self._cand_hdr(),
            ).status_code,
            403,
        )

    def test_04_admin_rbac_evidence_streaming_review_audit_and_no_auto_reject(self):
        self._grant_consents()
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())
        self._upload_chunk(self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "adm-v0")
        self._upload_chunk(self.raw_tok_a, "audio", 0, OGG_BYTES, "audio/ogg", "adm-a0")
        self._post_json(
            "/api/v1/test/proctoring/location/samples",
            {"latitude": 23.0225, "longitude": 72.5714, "accuracy": 40, "captured_at": int(time.time() * 1000), "idempotency_key": "adm-l0"},
            self._cand_hdr(),
        )
        chunk_v0 = ProctoringRecordingChunk.objects.get(idempotency_key="adm-v0")
        ev = ProctoringEvent.objects.filter(attempt=self.att_a).first()

        # Unauthorized / RBAC checks
        list_url = "/api/v1/admin/recruitment/proctoring/sessions"
        self.assertEqual(self.client.get(list_url).status_code, 401)
        self.assertEqual(self.client.get(list_url, HTTP_X_API_KEY=self.api_key.public_key).status_code, 401)
        self.assertEqual(self.client.get(list_url, **self._admin_hdr(role="support_admin")).status_code, 403)
        self.assertEqual(self.client.get(list_url, **self._cand_hdr()).status_code, 401)

        # Authorized reviewer list & detail (no object_key or raw GPS in list)
        r_list = self.client.get(list_url, **self._admin_hdr(role="reviewer"))
        self.assertEqual(r_list.status_code, 200)
        self.assertNotIn("23.022", r_list.content.decode("utf-8"))
        self.assertNotIn("object_key", r_list.content.decode("utf-8"))

        # Video evidence returns short-lived signed playback URL & streams with Range support
        r_vid = self.client.get(f"{list_url}/{self.att_a.id}/video", **self._admin_hdr(role="hiring_manager"))
        self.assertEqual(r_vid.status_code, 200)
        playback_url = json.loads(r_vid.content)["data"]["chunks"][0]["playback_url"]
        self.assertTrue(playback_url.startswith(f"/api/v1/admin/recruitment/proctoring/evidence/{chunk_v0.id}?"))

        # Stream full (200) and byte-range (206)
        r_full = self.client.get(playback_url)
        self.assertEqual(r_full.status_code, 200)
        self.assertEqual(r_full["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r_full["Cache-Control"], "private, no-store")
        full_body = b"".join(r_full.streaming_content) if getattr(r_full, "streaming", False) else r_full.content
        self.assertEqual(full_body, WEBM_BYTES)
        r_full.close()

        r_range = self.client.get(playback_url, HTTP_RANGE="bytes=0-7")
        self.assertEqual(r_range.status_code, 206)
        self.assertEqual(r_range["Content-Range"], f"bytes 0-7/{len(WEBM_BYTES)}")
        self.assertEqual(b"".join(r_range.streaming_content), WEBM_BYTES[:8])
        r_range.close()

        # Tampered & expired signed URLs rejected (403)
        tampered = playback_url[:-1] + ("0" if playback_url[-1] != "0" else "1")
        self.assertEqual(self.client.get(tampered).status_code, 403)
        with patch("api.services.proctoring_storage.time.time", return_value=time.time() + 3600):
            self.assertEqual(self.client.get(playback_url).status_code, 403)

        # Location evidence returns rounded samples + disclaimer; audit log has NO raw coords
        r_loc = self.client.get(f"{list_url}/{self.att_a.id}/location", **self._admin_hdr(role="super_admin"))
        self.assertEqual(r_loc.status_code, 200)
        loc_data = json.loads(r_loc.content)["data"]
        self.assertEqual(len(loc_data["samples"]), 1)
        loc_audit = AdminAuditLog.objects.filter(action="view_proctoring_location_evidence").first()
        self.assertIsNotNone(loc_audit)
        self.assertNotIn("23.022", json.dumps(loc_audit.details))

        # Audio & timeline endpoints
        self.assertEqual(self.client.get(f"{list_url}/{self.att_a.id}/audio", **self._admin_hdr()).status_code, 200)
        self.assertEqual(self.client.get(f"{list_url}/{self.att_a.id}/timeline", **self._admin_hdr()).status_code, 200)

        # Acknowledge event
        r_ack = self._post_json(
            f"/api/v1/admin/recruitment/proctoring/events/{ev.id}/acknowledge",
            {"review_note": "Checked manually"},
            self._admin_hdr(role="reviewer", email="checker@between.test"),
        )
        self.assertEqual(r_ack.status_code, 200)
        ev.refresh_from_db()
        self.assertEqual(ev.acknowledged_by, "checker@between.test")

        # Flagged proctoring review MUST NOT auto-reject candidate or change scores/pipeline_stage
        self.att_a.mcq_score = 88.0
        self.att_a.save(update_fields=["mcq_score"])
        r_rev = self._post_json(
            f"{list_url}/{self.att_a.id}/review",
            {
                "review_status": "flagged",
                "internal_notes": "Secret reviewer note",
                "evidence_checked": {"video": True, "audio": True, "location": True, "timeline": True},
            },
            self._admin_hdr(role="hiring_manager", email="hm@between.test"),
        )
        self.assertEqual(r_rev.status_code, 201)
        self.cand_a.refresh_from_db()
        self.att_a.refresh_from_db()
        self.assertEqual(self.cand_a.pipeline_stage, "aptitude")
        self.assertEqual(self.att_a.mcq_score, 88.0)

        # L1/L2 regression: non-ASCII signature -> 403 (never 500); huge Range digits -> 416 (never 500)
        self.assertEqual(
            self.client.get(f"/api/v1/admin/recruitment/proctoring/evidence/{chunk_v0.id}?exp=9999999999&sig=%C3%A9").status_code,
            403,
        )
        self.assertEqual(
            self.client.get(playback_url, HTTP_RANGE=f"bytes=0-{'9' * 5000}").status_code,
            416,
        )
        # L4 regression: list_proctoring_sessions writes sanitized audit log
        self.assertTrue(AdminAuditLog.objects.filter(action="list_proctoring_sessions").exists())

        # Candidate status MUST NOT expose internal review notes or flagged status
        r_cstatus = self.client.get("/api/v1/test/proctoring/session/status", **self._cand_hdr())
        self.assertNotIn("Secret reviewer note", r_cstatus.content.decode("utf-8"))
        self.assertNotIn("flagged", r_cstatus.content.decode("utf-8"))

    def test_05_retention_isolation_and_r2_honesty(self):
        # R2 unconfigured honesty (never makes network calls)
        with patch.dict(os.environ, {"R2_BUCKET_NAME": "", "R2_ACCESS_KEY_ID": "", "R2_SECRET_ACCESS_KEY": ""}, clear=False):
            r2 = proctoring_storage.R2ProctoringStorage()
            self.assertFalse(r2.is_configured())
            self.assertFalse(r2.status_dict()["verified_live"])
            with self.assertRaises(proctoring_storage.StorageNotConfiguredError):
                r2.put_chunk(
                    proctoring_storage.build_chunk_object_key(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "video", 0, ".webm"),
                    WEBM_BYTES,
                    "video/webm",
                )

        # Create expired evidence on att_a and unexpired evidence on att_b
        self._grant_consents(self.raw_tok_a)
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr(self.raw_tok_a))
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr(self.raw_tok_a))
        self._upload_chunk(self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "ret-v0")
        self._post_json(
            "/api/v1/test/proctoring/location/samples",
            {"latitude": 23.0225, "longitude": 72.5714, "accuracy": 25, "captured_at": int(time.time() * 1000), "idempotency_key": "ret-l0"},
            self._cand_hdr(self.raw_tok_a),
        )
        self.att_a.mcq_score = 91.5
        self.att_a.save(update_fields=["mcq_score"])

        rec_a = ProctoringRecording.objects.get(attempt=self.att_a)
        rec_a.retention_expires_at = timezone.now() - timedelta(days=1)
        rec_a.save(update_fields=["retention_expires_at"])
        chunk_a = ProctoringRecordingChunk.objects.get(idempotency_key="ret-v0")
        old_key = chunk_a.object_key

        self._grant_consents(self.raw_tok_b)
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr(self.raw_tok_b))
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr(self.raw_tok_b))
        self._upload_chunk(self.raw_tok_b, "video", 0, WEBM_BYTES, "video/webm", "ret-vb0")

        summary = proctoring_retention.purge_expired_proctoring_location_data(
            now=timezone.now(), dry_run=False, actor_email="retention-bot"
        )
        self.assertEqual(summary["recordings_purged"], 1)
        self.assertEqual(summary["location_samples_purged"], 1)
        self.assertEqual(summary["chunks_deleted"], 1)
        self.assertEqual(summary["storage_delete_errors"], 0)

        # Expired chunk removed from storage & object_key cleared; assessment score & candidate preserved!
        with self.assertRaises(FileNotFoundError):
            self.mem_storage.open_chunk(old_key)
        chunk_a.refresh_from_db()
        self.assertEqual(chunk_a.object_key, "")
        self.att_a.refresh_from_db()
        self.assertEqual(self.att_a.mcq_score, 91.5)
        self.assertTrue(Candidate.objects.filter(id=self.cand_a.id).exists())
        # Streaming deleted chunk returns 410 Gone
        self.assertEqual(
            self.client.get(
                f"/api/v1/admin/recruitment/proctoring/evidence/{chunk_a.id}",
                **self._admin_hdr(),
            ).status_code,
            410,
        )
        # Unexpired cand_b chunk remains intact
        chunk_b = ProctoringRecordingChunk.objects.get(idempotency_key="ret-vb0")
        self.assertNotEqual(chunk_b.object_key, "")
        # Idempotent second run purges nothing
        summary2 = proctoring_retention.purge_expired_proctoring_location_data(
            now=timezone.now(), dry_run=False, actor_email="retention-bot"
        )
        self.assertEqual(summary2["recordings_purged"], 0)
        self.assertEqual(summary2["chunks_deleted"], 0)

    def test_06_local_private_storage_adapter(self):
        with tempfile.TemporaryDirectory() as priv_dir, tempfile.TemporaryDirectory() as pub_dir, override_settings(
            PROCTORING_LOCAL_ROOT=priv_dir,
            UPLOAD_DIR=pub_dir,
            PROCTORING_ALLOW_LOCAL_DEV_STORAGE=True,
        ):
            ls = proctoring_storage.LocalPrivateProctoringStorage(root_dir=priv_dir)
            key = proctoring_storage.build_chunk_object_key(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "video", 0, ".webm")
            ls.put_chunk(key, WEBM_BYTES, "video/webm")
            fh, sz = ls.open_chunk(key)
            try:
                self.assertEqual(sz, len(WEBM_BYTES))
                self.assertEqual(fh.read(), WEBM_BYTES)
            finally:
                fh.close()
            self.assertTrue(ls.delete_object(key))
            self.assertFalse(ls.delete_object(key))

    def test_07_audit_regressions_h1_m1_m2_m3_l5(self):
        # H1: single-modality round returns explicit per-track consent booleans on consent/status endpoints
        self.round_mcq.proctoring_policy = {"require_camera": True, "require_microphone": False, "location_mode": "required_gps"}
        self.round_mcq.save(update_fields=["proctoring_policy"])
        r_con = self._grant_consents(cam=True, mic=False, loc=True)
        self.assertEqual(r_con.status_code, 201)
        con_data = json.loads(r_con.content)["data"]
        self.assertTrue(con_data["camera_consent_recorded"])
        self.assertFalse(con_data["microphone_consent_recorded"])
        r_init = self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self.assertEqual(r_init.status_code, 200)
        r_st = self.client.get("/api/v1/test/proctoring/session/status", **self._cand_hdr())
        self.assertEqual(r_st.status_code, 200)
        st_prereqs = json.loads(r_st.content)["data"]["prerequisites"]
        self.assertTrue(st_prereqs["camera_consent_recorded"])
        self.assertFalse(st_prereqs["microphone_consent_recorded"])

        # M3: server-only lifecycle event forged by candidate -> 400
        for forged in ("consent_recorded", "consent_withdrawn", "session_finalized", "location_permission_granted"):
            self.assertEqual(
                self._post_json("/api/v1/test/proctoring/events", {"event_type": forged}, self._cand_hdr()).status_code,
                400,
            )

        # M2: legacy /location preserves initial anchor coords & computes drift instead of resetting to 0
        now_ms = int(time.time() * 1000)
        self.assertEqual(
            self._post_json(
                "/api/v1/test/proctoring/location",
                {"latitude": 23.0225, "longitude": 72.5714, "accuracy": 30, "captured_at": now_ms},
                self._cand_hdr(),
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post_json(
                "/api/v1/test/proctoring/location",
                {"latitude": 23.0300, "longitude": 72.5800, "accuracy": 30, "captured_at": now_ms},
                self._cand_hdr(),
            ).status_code,
            200,
        )
        rec = ProctoringRecording.objects.get(attempt=self.att_a)
        self.assertEqual(rec.initial_lat, round(23.0225, 3))
        self.assertGreater(rec.location_drift_m, 100.0)

        # L5: complete_session is idempotent and cannot downgrade completed -> incomplete
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())
        self.assertEqual(self._upload_chunk(self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "l5-v0").status_code, 201)
        r_c1 = self._post_json("/api/v1/test/proctoring/session/complete", {"reason": "submitted"}, self._cand_hdr())
        self.assertEqual(json.loads(r_c1.content)["data"]["session_state"], "completed")
        r_c2 = self._post_json(
            "/api/v1/test/proctoring/session/complete",
            {"reason": "submitted", "expected_video_chunks": 99},
            self._cand_hdr(),
        )
        self.assertEqual(json.loads(r_c2.content)["data"]["session_state"], "completed")

        # M1: retention keeps object_key intact when storage.delete_object fails (retryable!)
        rec.retention_expires_at = timezone.now() - timedelta(days=1)
        rec.save(update_fields=["retention_expires_at"])
        chunk = ProctoringRecordingChunk.objects.get(idempotency_key="l5-v0")
        orig_key = chunk.object_key
        failing_storage = MagicMock()
        failing_storage.delete_object.side_effect = OSError("transient R2 failure")
        res_fail = proctoring_retention.purge_expired_proctoring_location_data(
            now=timezone.now(), dry_run=False, actor_email="ret", storage=failing_storage
        )
        self.assertEqual(res_fail["storage_delete_errors"], 1)
        self.assertEqual(res_fail["chunks_deleted"], 0)
        chunk.refresh_from_db()
        self.assertEqual(chunk.object_key, orig_key)
        self.assertEqual(chunk.error_message, "retention_delete_retry_pending")

        # Retry succeeds -> now clears object_key cleanly
        res_ok = proctoring_retention.purge_expired_proctoring_location_data(
            now=timezone.now(), dry_run=False, actor_email="ret", storage=self.mem_storage
        )
        self.assertEqual(res_ok["chunks_deleted"], 1)
        self.assertEqual(res_ok["storage_delete_errors"], 0)
        chunk.refresh_from_db()
        self.assertEqual(chunk.object_key, "")

    def test_08_phase3m_streaming_integrity_for_range_large_and_errors(self):
        """Phase 3M: verify SHA-256 before serving 200, 206 Range, >25 MB, corrupted, and missing checksums."""
        import hashlib
        import io
        from api.models import AdminAuditLog

        self._grant_consents()
        self._post_json("/api/v1/test/proctoring/session/init", {}, self._cand_hdr())
        self._post_json("/api/v1/test/proctoring/session/start", {}, self._cand_hdr())
        self.assertEqual(
            self._upload_chunk(self.raw_tok_a, "video", 0, WEBM_BYTES, "video/webm", "p3m-v0").status_code,
            201,
        )
        chunk = ProctoringRecordingChunk.objects.get(idempotency_key="p3m-v0")
        ev_url = f"/api/v1/admin/recruitment/proctoring/evidence/{chunk.id}"
        auth_hdr = self._admin_hdr(role="hiring_manager")

        # 1. Valid full (200) and partial Range (206)
        r_full = self.client.get(ev_url, **auth_hdr)
        self.assertEqual(r_full.status_code, 200)
        body_full = b"".join(r_full.streaming_content) if getattr(r_full, "streaming", False) else r_full.content
        self.assertEqual(body_full, WEBM_BYTES)
        r_full.close()

        r_part = self.client.get(ev_url, HTTP_RANGE="bytes=2-9", **auth_hdr)
        self.assertEqual(r_part.status_code, 206)
        self.assertEqual(r_part["Content-Range"], f"bytes 2-9/{len(WEBM_BYTES)}")
        body_part = b"".join(r_part.streaming_content) if getattr(r_part, "streaming", False) else r_part.content
        self.assertEqual(body_part, WEBM_BYTES[2:10])
        r_part.close()

        # 2. Invalid / unsatisfiable Range -> 416
        r_416 = self.client.get(ev_url, HTTP_RANGE="bytes=99999-100000", **auth_hdr)
        self.assertEqual(r_416.status_code, 416)
        self.assertEqual(r_416["Content-Range"], f"bytes */{len(WEBM_BYTES)}")

        # 3. Corrupted chunk via Range (206 attempt) AND full (200 attempt) -> 422 chunk_corrupted, zero bytes
        tampered_bytes = WEBM_BYTES[:-1] + bytes([WEBM_BYTES[-1] ^ 0xFF])
        self.mem_storage.put_chunk(chunk.object_key, tampered_bytes, "video/webm")

        for rng in ("", "bytes=0-3"):
            hdrs = dict(auth_hdr)
            if rng:
                hdrs["HTTP_RANGE"] = rng
            r_bad = self.client.get(ev_url, **hdrs)
            self.assertEqual(r_bad.status_code, 422)
            payload = json.loads(r_bad.content)
            self.assertEqual(payload["data"]["code"], "chunk_corrupted")
            self.assertNotIn(tampered_bytes[:4].decode("latin1"), r_bad.content.decode("latin1"))
            self.assertEqual(r_bad["Cache-Control"], "private, no-store")
            self.assertEqual(r_bad["X-Content-Type-Options"], "nosniff")

        self.assertGreaterEqual(
            AdminAuditLog.objects.filter(action="stream_proctoring_evidence_corrupted", target_id=str(chunk.id)).count(),
            2,
        )

        # 4. Missing/blank sha256_checksum fails closed -> 422
        self.mem_storage.put_chunk(chunk.object_key, WEBM_BYTES, "video/webm")
        orig_sha = chunk.sha256_checksum
        chunk.sha256_checksum = ""
        chunk.save(update_fields=["sha256_checksum"])
        r_missing_sha = self.client.get(ev_url, HTTP_RANGE="bytes=0-3", **auth_hdr)
        self.assertEqual(r_missing_sha.status_code, 422)
        self.assertEqual(json.loads(r_missing_sha.content)["data"]["code"], "chunk_corrupted")
        chunk.sha256_checksum = orig_sha
        chunk.save(update_fields=["sha256_checksum"])

        # 5. Large payload (>25 MB) verified via constant-memory streaming (valid & corrupted)
        large_size = 26 * 1024 * 1024
        class _FakeLargeStream:
            def __init__(self, total, byte_val):
                self._total = total
                self._pos = 0
                self._byte = byte_val
            def seekable(self):
                return True
            def seek(self, pos):
                self._pos = pos
            def read(self, n=-1):
                if self._pos >= self._total:
                    return b""
                count = (self._total - self._pos) if n is None or n < 0 else min(n, self._total - self._pos)
                self._pos += count
                return self._byte * count
            def close(self):
                pass

        large_hasher = hashlib.sha256()
        rem = large_size
        block = b"A" * 65536
        while rem > 0:
            take = min(rem, len(block))
            large_hasher.update(block[:take])
            rem -= take
        chunk.sha256_checksum = large_hasher.hexdigest()
        chunk.size_bytes = large_size
        chunk.save(update_fields=["sha256_checksum", "size_bytes"])

        large_storage = MagicMock()
        large_storage.open_chunk.side_effect = lambda _k: (_FakeLargeStream(large_size, b"A"), large_size)
        with patch("api.views.admin_proctoring.get_proctoring_storage", return_value=large_storage):
            r_large_ok = self.client.get(ev_url, HTTP_RANGE="bytes=0-15", **auth_hdr)
            self.assertEqual(r_large_ok.status_code, 206)
            large_body = b"".join(r_large_ok.streaming_content) if getattr(r_large_ok, "streaming", False) else r_large_ok.content
            self.assertEqual(large_body, b"A" * 16)
            r_large_ok.close()

        large_corrupt = MagicMock()
        large_corrupt.open_chunk.side_effect = lambda _k: (_FakeLargeStream(large_size, b"B"), large_size)
        with patch("api.views.admin_proctoring.get_proctoring_storage", return_value=large_corrupt):
            r_large_bad = self.client.get(ev_url, HTTP_RANGE="bytes=0-15", **auth_hdr)
            self.assertEqual(r_large_bad.status_code, 422)
            self.assertEqual(json.loads(r_large_bad.content)["data"]["code"], "chunk_corrupted")

        # 6. Storage error -> generic 500 with no internal path leaked
        err_storage = MagicMock()
        err_storage.open_chunk.side_effect = RuntimeError("/secret/internal/bucket/path")
        with patch("api.views.admin_proctoring.get_proctoring_storage", return_value=err_storage):
            r_err = self.client.get(ev_url, **auth_hdr)
            self.assertEqual(r_err.status_code, 500)
            self.assertNotIn("/secret/internal", r_err.content.decode("utf-8"))


