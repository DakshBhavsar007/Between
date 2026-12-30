"""
Phase 3J.2 — Public Branding Upload Hardening Tests
───────────────────────────────────────────────────
Strictly local, isolated SQLite :memory:, zero live DB/Redis, zero network calls.

Covers:
1. Valid PNG, JPEG, and WEBP served from disk via FileResponse with 200,
   Content-Type, Content-Length, X-Content-Type-Options: nosniff,
   Cache-Control: public, max-age=300, and exact streaming bytes.
2. Leaf symlink rejected (403) — OS symlink when permitted plus deterministic
   os.path.islink mock for non-admin Windows environments.
3. Intermediate directory symlink (`companies` and `companies/<uuid>`) pointing
   outside UPLOAD_DIR AND inside UPLOAD_DIR (e.g. `offer_letters/`) rejected (403).
4. Realpath mismatch (`realpath != abspath` under safe_root) and unexpected
   subdirectory target rejected (403).
5. Single-open TOCTOU prevention: `django.views.static.serve` is NOT imported or
   called; `FileResponse` streams the exact file handle returned by `os.fdopen(os.open(...))`
   and closes it cleanly; `ELOOP` from `os.open` returns 403.
6. Non-regular files (real directory on disk + mocked S_IFDIR/S_IFIFO with fd
   cleanup), oversized (>2 MiB), empty (0-byte), fake HTML `.png`, and JPEG
   bytes disguised as `.png` are rejected (403).
7. DB base64 fallback remains intact with strict headers when disk file is absent;
   `/health`, `/healthz`, and `/photos/` routes are unaffected.
"""

import base64
import errno
import os
import stat
import tempfile
import uuid
from unittest.mock import MagicMock, patch

from django.db import connections
from django.http import FileResponse
from django.test import Client, TestCase, override_settings

from api.models import Company
from api.services.private_documents import MAX_BRANDING_IMAGE_BYTES
from vishleshan_backend import urls as root_urls

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 24


@override_settings(
    ROOT_URLCONF="vishleshan_backend.urls",
    ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
    SECURE_SSL_REDIRECT=False,
)
class Phase3J2UploadHardeningTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert connections["default"].vendor == "sqlite"
        cls.client = Client()

    def setUp(self):
        self.company = Company.objects.create(
            name="P3J2 Co",
            email=f"p3j2-{uuid.uuid4().hex[:6]}@example.test",
            password_hash="h",
            email_verified=True,
            tier="free",
        )
        self.other_company_id = str(uuid.uuid4())

    def tearDown(self):
        Company.objects.all().delete()

    def _write_logo(self, root_dir: str, rel_name: str, data: bytes) -> str:
        rel_path = f"companies/{self.company.id}/{rel_name}"
        full_path = os.path.join(root_dir, "companies", str(self.company.id), rel_name)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as fh:
            fh.write(data)
        return rel_path, full_path

    def test_01_valid_png_jpeg_webp_served_via_fileresponse_with_headers(self):
        cases = (
            (f"logo_{'1' * 32}.png", PNG_BYTES, "image/png"),
            (f"logo_{'2' * 32}.jpg", JPEG_BYTES, "image/jpeg"),
            (f"logo_{'3' * 32}.jpeg", JPEG_BYTES, "image/jpeg"),
            (f"logo_{'4' * 32}.webp", WEBP_BYTES, "image/webp"),
        )
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            for fname, payload, expected_mime in cases:
                with self.subTest(filename=fname):
                    rel_path, _ = self._write_logo(tmp_dir, fname, payload)
                    resp = self.client.get(f"/uploads/{rel_path}")
                    try:
                        self.assertEqual(resp.status_code, 200)
                        self.assertIsInstance(resp, FileResponse)
                        self.assertEqual(resp["Content-Type"], expected_mime)
                        self.assertEqual(resp["Content-Length"], str(len(payload)))
                        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
                        self.assertEqual(resp["Cache-Control"], "public, max-age=300")
                        self.assertEqual(b"".join(resp.streaming_content), payload)
                    finally:
                        resp.close()

    def test_02_streams_exact_opened_handle_without_static_serve(self):
        self.assertFalse(hasattr(root_urls, "serve"))
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            fname = f"logo_{'a' * 32}.png"
            rel_path, full_path = self._write_logo(tmp_dir, fname, PNG_BYTES)

            captured = {}
            real_open = os.open
            real_fdopen = os.fdopen

            def spy_open(path, flags, *args, **kwargs):
                captured["open_count"] = captured.get("open_count", 0) + 1
                captured["open_path"] = path
                captured["open_flags"] = flags
                fd = real_open(path, flags, *args, **kwargs)
                captured["fd"] = fd
                return fd

            def spy_fdopen(fd, *args, **kwargs):
                fh = real_fdopen(fd, *args, **kwargs)
                captured["fh"] = fh
                return fh

            with patch("django.views.static.serve", side_effect=AssertionError("static.serve must not be called")), \
                 patch.object(root_urls.os, "open", side_effect=spy_open), \
                 patch.object(root_urls.os, "fdopen", side_effect=spy_fdopen), \
                 patch.object(root_urls, "FileResponse", wraps=FileResponse) as spy_fr:
                resp = self.client.get(f"/uploads/{rel_path}")
                try:
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(captured["open_count"], 1)
                    self.assertEqual(
                        os.path.normcase(os.path.abspath(captured["open_path"])),
                        os.path.normcase(os.path.abspath(full_path)),
                    )
                    if hasattr(os, "O_NOFOLLOW"):
                        self.assertTrue(captured["open_flags"] & os.O_NOFOLLOW)
                    spy_fr.assert_called_once()
                    self.assertIs(spy_fr.call_args[0][0], captured["fh"])
                    self.assertEqual(b"".join(resp.streaming_content), PNG_BYTES)
                finally:
                    resp.close()
                self.assertTrue(captured["fh"].closed)

    def test_03_leaf_and_intermediate_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_dir, \
             tempfile.TemporaryDirectory() as outside_dir, \
             patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            fname = f"logo_{'b' * 32}.png"
            rel_path, full_path = self._write_logo(tmp_dir, fname, PNG_BYTES)
            safe_root = os.path.realpath(os.path.abspath(tmp_dir))
            companies_dir = os.path.join(safe_root, "companies")
            company_uuid_dir = os.path.join(companies_dir, str(self.company.id))
            leaf_path = os.path.join(company_uuid_dir, fname)

            real_islink = os.path.islink
            # Deterministic checks for non-admin Windows environments
            for symlinked_component in (companies_dir, company_uuid_dir, leaf_path):
                with self.subTest(mock_islink=symlinked_component):
                    target_norm = os.path.normcase(os.path.abspath(symlinked_component))
                    with patch.object(
                        root_urls.os.path,
                        "islink",
                        side_effect=lambda p, t=target_norm: True if os.path.normcase(os.path.abspath(p)) == t else real_islink(p),
                    ):
                        resp = self.client.get(f"/uploads/{rel_path}")
                        self.assertEqual(resp.status_code, 403)

            # Real OS leaf symlink (when OS allows symlinks)
            outside_png = os.path.join(outside_dir, "outside.png")
            with open(outside_png, "wb") as fh:
                fh.write(PNG_BYTES)
            leaf_sym_name = f"logo_{'c' * 32}.png"
            leaf_sym_path = os.path.join(company_uuid_dir, leaf_sym_name)
            try:
                os.symlink(outside_png, leaf_sym_path)
                self.assertEqual(
                    self.client.get(f"/uploads/companies/{self.company.id}/{leaf_sym_name}").status_code,
                    403,
                )
            except (OSError, NotImplementedError):
                pass

            # Real OS intermediate directory symlinks: outside UPLOAD_DIR & inside UPLOAD_DIR (offer_letters/)
            offer_dir = os.path.join(safe_root, "offer_letters")
            os.makedirs(offer_dir, exist_ok=True)
            with open(os.path.join(offer_dir, fname), "wb") as fh:
                fh.write(PNG_BYTES)
            with open(os.path.join(outside_dir, fname), "wb") as fh:
                fh.write(PNG_BYTES)

            for label, target_dir in (("outside", outside_dir), ("inside_offer_letters", offer_dir)):
                sym_uuid = str(uuid.uuid4())
                sym_dir = os.path.join(companies_dir, sym_uuid)
                try:
                    os.symlink(target_dir, sym_dir, target_is_directory=True)
                    with self.subTest(os_dir_symlink=label):
                        self.assertEqual(
                            self.client.get(f"/uploads/companies/{sym_uuid}/{fname}").status_code,
                            403,
                        )
                except (OSError, NotImplementedError):
                    pass

            # Simulate POSIX O_NOFOLLOW ELOOP race on os.open -> 403
            with patch.object(root_urls.os, "open", side_effect=OSError(errno.ELOOP, "Too many symbolic links")):
                self.assertEqual(self.client.get(f"/uploads/{rel_path}").status_code, 403)

            # Verify valid file path reference was used (unused-var guard)
            self.assertTrue(os.path.isfile(full_path))

    def test_04_realpath_mismatch_and_subdir_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_dir, \
             tempfile.TemporaryDirectory() as outside_dir, \
             patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            fname = f"logo_{'d' * 32}.png"
            rel_path, _ = self._write_logo(tmp_dir, fname, PNG_BYTES)
            safe_root = os.path.realpath(os.path.abspath(tmp_dir))
            candidate = os.path.join(safe_root, "companies", str(self.company.id), fname)
            cand_norm = os.path.normcase(os.path.abspath(candidate))

            offer_target = os.path.join(safe_root, "offer_letters", fname)
            sibling_target = os.path.join(safe_root, "companies", self.other_company_id, fname)
            outside_target = os.path.join(outside_dir, fname)

            real_realpath = os.path.realpath
            for label, fake_real in (
                ("inside_offer_letters", offer_target),
                ("sibling_company_uuid", sibling_target),
                ("outside_upload_dir", outside_target),
            ):
                with self.subTest(realpath_redirect=label):
                    with patch.object(
                        root_urls.os.path,
                        "realpath",
                        side_effect=lambda p, fr=fake_real: fr if os.path.normcase(os.path.abspath(p)) == cand_norm else real_realpath(p),
                    ):
                        resp = self.client.get(f"/uploads/{rel_path}")
                        self.assertEqual(resp.status_code, 403)

    def test_05_non_regular_oversized_empty_and_fake_files_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            # 0-byte empty file -> 403
            empty_rel, _ = self._write_logo(tmp_dir, f"logo_{'1' * 31}0.png", b"")
            self.assertEqual(self.client.get(f"/uploads/{empty_rel}").status_code, 403)

            # Oversized (> 2 MiB) -> 403
            big_rel, _ = self._write_logo(
                tmp_dir,
                f"logo_{'2' * 31}0.png",
                PNG_BYTES + b"\x00" * (MAX_BRANDING_IMAGE_BYTES + 1),
            )
            self.assertEqual(self.client.get(f"/uploads/{big_rel}").status_code, 403)

            # Fake HTML disguised as .png -> 403
            html_rel, _ = self._write_logo(tmp_dir, f"logo_{'3' * 31}0.png", b"<html><script>alert(1)</script></html>")
            self.assertEqual(self.client.get(f"/uploads/{html_rel}").status_code, 403)

            # JPEG bytes disguised as .png -> 403
            mismatch_rel, _ = self._write_logo(tmp_dir, f"logo_{'4' * 31}0.png", JPEG_BYTES)
            self.assertEqual(self.client.get(f"/uploads/{mismatch_rel}").status_code, 403)

            # Real directory named logo_<32hex>.png -> 403
            dir_name = f"logo_{'5' * 31}0.png"
            dir_path = os.path.join(tmp_dir, "companies", str(self.company.id), dir_name)
            os.makedirs(dir_path, exist_ok=True)
            self.assertEqual(self.client.get(f"/uploads/companies/{self.company.id}/{dir_name}").status_code, 403)

            # Mocked non-regular st_mode (FIFO / DIR) via os.fstat -> 403 and fd closed
            valid_rel, _ = self._write_logo(tmp_dir, f"logo_{'6' * 31}0.png", PNG_BYTES)
            real_close = os.close
            for mode_name, mode_bits in (("fifo", stat.S_IFIFO | 0o600), ("dir", stat.S_IFDIR | 0o755)):
                with self.subTest(mock_mode=mode_name):
                    fake_st = MagicMock()
                    fake_st.st_mode = mode_bits
                    fake_st.st_size = len(PNG_BYTES)
                    with patch.object(root_urls.os, "fstat", return_value=fake_st), \
                         patch.object(root_urls.os, "close", side_effect=real_close) as spy_close:
                        resp = self.client.get(f"/uploads/{valid_rel}")
                        self.assertEqual(resp.status_code, 403)
                        spy_close.assert_called_once()

    def test_06_db_base64_fallback_and_unchanged_routes(self):
        self.company.logo_path = f"data:image/png;base64,{base64.b64encode(PNG_BYTES).decode('ascii')}"
        self.company.save(update_fields=["logo_path"])
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(os.environ, {"UPLOAD_DIR": tmp_dir}):
            resp = self.client.get(f"/uploads/companies/{self.company.id}/logo_{'f' * 32}.png")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp["Content-Type"], "image/png")
            self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
            self.assertEqual(resp["Cache-Control"], "public, max-age=300")
            self.assertEqual(resp.content, PNG_BYTES)

        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/photos/any.png").status_code, 403)
