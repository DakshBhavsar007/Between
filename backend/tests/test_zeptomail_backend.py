import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.test import SimpleTestCase, override_settings
import httpx

from api.services import email_service
from api.services.zeptomail_backend import (
    DEFAULT_ZOHO_CPAAS_API_URL,
    ZohoCPaaSEmailBackend,
    ZohoCPaaSError,
)

FAKE_TOKEN = "fake-test-token-do-not-use-999"
BACKEND_PATH = "api.services.zeptomail_backend.ZohoCPaaSEmailBackend"
BACKEND_DIR = Path(__file__).resolve().parent.parent


def _make_mock_client(side_effect=None, return_value=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    elif return_value is not None:
        mock_client.post.return_value = return_value
    return mock_client


def _make_response(status_code=200, json_body=None, json_raises=False):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    if json_raises:
        resp.json.side_effect = ValueError("No JSON")
    else:
        resp.json.return_value = json_body if json_body is not None else {}
    return resp


@override_settings(
    EMAIL_BACKEND=BACKEND_PATH,
    DEFAULT_FROM_EMAIL="Between AI <support@between.indevs.in>",
    ZOHO_CPAAS_API_URL=DEFAULT_ZOHO_CPAAS_API_URL,
    ZOHO_CPAAS_API_KEY=FAKE_TOKEN,
    ZOHO_CPAAS_TIMEOUT=12.0,
)
class ZohoCPaaSEmailBackendTests(SimpleTestCase):
    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_send_multipart_email_success_and_payload_format(self, mock_client_cls):
        mock_client = _make_mock_client(
            return_value=_make_response(201, {"request_id": "req-abc-123"})
        )
        mock_client_cls.return_value = mock_client

        msg = EmailMultiAlternatives(
            subject="Welcome to Between AI",
            body="Plain text welcome body",
            from_email="Between AI <support@between.indevs.in>",
            to=["Alice Example <alice@example.org>"],
        )
        msg.attach_alternative("<p>HTML welcome body</p>", "text/html")

        backend = ZohoCPaaSEmailBackend()
        with self.assertLogs("api.services.zeptomail_backend", level="INFO") as logs:
            sent = backend.send_messages([msg])

        self.assertEqual(sent, 1)
        mock_client_cls.assert_called_once_with(timeout=12.0)
        args, kwargs = mock_client.post.call_args
        self.assertEqual(args[0], "https://cpaas.zoho.in/v1.1/email")
        self.assertEqual(
            kwargs["headers"],
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Zoho-enczapikey {FAKE_TOKEN}",
            },
        )
        self.assertEqual(
            kwargs["json"],
            {
                "from": {"address": "support@between.indevs.in", "name": "Between AI"},
                "to": [{"email_address": {"address": "alice@example.org", "name": "Alice Example"}}],
                "subject": "Welcome to Between AI",
                "htmlbody": "<p>HTML welcome body</p>",
                "textbody": "Plain text welcome body",
            },
        )
        joined_logs = "\n".join(logs.output)
        self.assertIn("req-abc-123", joined_logs)
        self.assertNotIn(FAKE_TOKEN, joined_logs)
        self.assertNotIn("Authorization", joined_logs)
        self.assertNotIn("alice@example.org", joined_logs)
        self.assertNotIn("Welcome to Between AI", joined_logs)
        self.assertNotIn("HTML welcome body", joined_logs)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_html_only_and_plain_only_and_optional_headers(self, mock_client_cls):
        mock_client = _make_mock_client(return_value=_make_response(200, {}))
        mock_client_cls.return_value = mock_client

        html_msg = EmailMessage(
            subject="HTML Only",
            body="<div><b>Hello</b></div>",
            from_email="support@between.indevs.in",
            to=["bob@example.org"],
            cc=["Carol <carol@example.org>"],
            bcc=["dave@example.org"],
            reply_to=["Help Desk <support@between.indevs.in>"],
        )
        html_msg.content_subtype = "html"

        plain_msg = EmailMessage(
            subject="Plain Only",
            body="Just text",
            from_email="Between AI <support@between.indevs.in>",
            to=["eve@example.org"],
        )

        backend = ZohoCPaaSEmailBackend()
        sent = backend.send_messages([html_msg, plain_msg])
        self.assertEqual(sent, 2)
        self.assertEqual(mock_client_cls.call_count, 1)

        first_payload = mock_client.post.call_args_list[0].kwargs["json"]
        self.assertEqual(first_payload["from"], {"address": "support@between.indevs.in"})
        self.assertEqual(first_payload["htmlbody"], "<div><b>Hello</b></div>")
        self.assertNotIn("textbody", first_payload)
        self.assertEqual(
            first_payload["cc"],
            [{"email_address": {"address": "carol@example.org", "name": "Carol"}}],
        )
        self.assertEqual(
            first_payload["bcc"],
            [{"email_address": {"address": "dave@example.org"}}],
        )
        self.assertEqual(
            first_payload["reply_to"],
            [{"address": "support@between.indevs.in", "name": "Help Desk"}],
        )

        second_payload = mock_client.post.call_args_list[1].kwargs["json"]
        self.assertEqual(second_payload["textbody"], "Just text")
        self.assertNotIn("htmlbody", second_payload)
        self.assertNotIn("cc", second_payload)
        self.assertNotIn("bcc", second_payload)
        self.assertNotIn("reply_to", second_payload)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_api_key_prefix_is_normalized_without_double_prefix(self, mock_client_cls):
        mock_client = _make_mock_client(return_value=_make_response(200, {}))
        mock_client_cls.return_value = mock_client

        backend = ZohoCPaaSEmailBackend(api_key=f"Zoho-enczapikey {FAKE_TOKEN}")
        msg = EmailMessage("Hi", "Body", "support@between.indevs.in", ["to@example.org"])
        self.assertEqual(backend.send_messages([msg]), 1)

        auth_header = mock_client.post.call_args.kwargs["headers"]["Authorization"]
        self.assertEqual(auth_header, f"Zoho-enczapikey {FAKE_TOKEN}")

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_empty_messages_and_empty_recipients_make_no_http_calls(self, mock_client_cls):
        mock_client = _make_mock_client(return_value=_make_response(200, {}))
        mock_client_cls.return_value = mock_client

        backend = ZohoCPaaSEmailBackend()
        self.assertEqual(backend.send_messages([]), 0)
        msg_no_to = EmailMessage("Hi", "Body", "support@between.indevs.in", [])
        self.assertEqual(backend.send_messages([msg_no_to]), 0)
        mock_client.post.assert_not_called()

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_attachments_skipped_with_sanitized_warning(self, mock_client_cls):
        mock_client = _make_mock_client(return_value=_make_response(200, {}))
        mock_client_cls.return_value = mock_client

        msg = EmailMessage("With file", "Body", "support@between.indevs.in", ["user@example.org"])
        msg.attach("secret-doc.pdf", b"%PDF-1.4 secret", "application/pdf")

        backend = ZohoCPaaSEmailBackend()
        with self.assertLogs("api.services.zeptomail_backend", level="WARNING") as logs:
            sent = backend.send_messages([msg])

        self.assertEqual(sent, 1)
        joined = "\n".join(logs.output)
        self.assertIn("skipped 1 attachment", joined)
        self.assertNotIn("secret-doc.pdf", joined)
        self.assertNotIn("PDF-1.4", joined)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_authentication_failures_401_and_403(self, mock_client_cls):
        for status_code in (401, 403):
            mock_client = _make_mock_client(
                return_value=_make_response(
                    status_code,
                    {
                        "error": {
                            "code": "TM_4001",
                            "message": f"Invalid key Zoho-enczapikey {FAKE_TOKEN} for user@example.org",
                        }
                    },
                )
            )
            mock_client_cls.return_value = mock_client
            msg = EmailMessage("OTP 482913", "Secret 482913", "support@between.indevs.in", ["user@example.org"])

            backend_strict = ZohoCPaaSEmailBackend(fail_silently=False)
            with self.assertLogs("api.services.zeptomail_backend", level="ERROR") as logs:
                with self.assertRaises(ZohoCPaaSError) as ctx:
                    backend_strict.send_messages([msg])

            self.assertIn(f"HTTP {status_code}", str(ctx.exception))
            self.assertIn("TM_4001", str(ctx.exception))
            self.assertNotIn(FAKE_TOKEN, str(ctx.exception))
            self.assertNotIn("user@example.org", str(ctx.exception))
            self.assertNotIn(FAKE_TOKEN, "\n".join(logs.output))

            backend_silent = ZohoCPaaSEmailBackend(fail_silently=True)
            with self.assertLogs("api.services.zeptomail_backend", level="ERROR"):
                self.assertEqual(backend_silent.send_messages([msg]), 0)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_api_failures_400_json_and_500_non_json(self, mock_client_cls):
        msg = EmailMessage("Subj", "Body", "support@between.indevs.in", ["user@example.org"])

        mock_client_400 = _make_mock_client(
            return_value=_make_response(
                400,
                {"error": {"code": "SM_111", "message": "From address not verified"}},
            )
        )
        mock_client_cls.return_value = mock_client_400
        with self.assertRaises(ZohoCPaaSError) as ctx_400:
            ZohoCPaaSEmailBackend(fail_silently=False).send_messages([msg])
        self.assertIn("HTTP 400", str(ctx_400.exception))
        self.assertIn("SM_111", str(ctx_400.exception))

        mock_client_500 = _make_mock_client(
            return_value=_make_response(500, json_raises=True)
        )
        mock_client_cls.return_value = mock_client_500
        with self.assertRaises(ZohoCPaaSError) as ctx_500:
            ZohoCPaaSEmailBackend(fail_silently=False).send_messages([msg])
        self.assertIn("HTTP 500", str(ctx_500.exception))
        self.assertIn("Non-JSON", str(ctx_500.exception))

        with self.assertLogs("api.services.zeptomail_backend", level="ERROR"):
            self.assertEqual(ZohoCPaaSEmailBackend(fail_silently=True).send_messages([msg]), 0)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_batch_partial_failure_when_fail_silently(self, mock_client_cls):
        mock_client = _make_mock_client(
            side_effect=[
                _make_response(502, json_raises=True),
                _make_response(200, {"request_id": "req-second"}),
            ]
        )
        mock_client_cls.return_value = mock_client
        msgs = [
            EmailMessage("First", "Body 1", "support@between.indevs.in", ["one@example.org"]),
            EmailMessage("Second", "Body 2", "support@between.indevs.in", ["two@example.org"]),
        ]
        with self.assertLogs("api.services.zeptomail_backend", level="ERROR"):
            sent = ZohoCPaaSEmailBackend(fail_silently=True).send_messages(msgs)
        self.assertEqual(sent, 1)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_timeout_and_network_error(self, mock_client_cls):
        msg = EmailMessage("Subj", "Body", "support@between.indevs.in", ["user@example.org"])

        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ReadTimeout("timed out")
        )
        with self.assertRaises(ZohoCPaaSError) as ctx_timeout:
            ZohoCPaaSEmailBackend(fail_silently=False).send_messages([msg])
        self.assertIn("timed out", str(ctx_timeout.exception))
        self.assertIsNone(ctx_timeout.exception.__cause__)

        with self.assertLogs("api.services.zeptomail_backend", level="ERROR"):
            self.assertEqual(ZohoCPaaSEmailBackend(fail_silently=True).send_messages([msg]), 0)

        mock_client_cls.return_value = _make_mock_client(
            side_effect=httpx.ConnectError(f"conn failed with {FAKE_TOKEN}")
        )
        with self.assertRaises(ZohoCPaaSError) as ctx_net:
            ZohoCPaaSEmailBackend(fail_silently=False).send_messages([msg])
        self.assertIn("ConnectError", str(ctx_net.exception))
        self.assertNotIn(FAKE_TOKEN, str(ctx_net.exception))
        self.assertIsNone(ctx_net.exception.__cause__)

    @patch("api.services.zeptomail_backend.httpx.Client")
    @override_settings(ZOHO_CPAAS_API_KEY="")
    def test_missing_api_key_aborts_without_http_call(self, mock_client_cls):
        msg = EmailMessage("Subj", "Body", "support@between.indevs.in", ["user@example.org"])
        with self.assertRaises(ZohoCPaaSError) as ctx:
            ZohoCPaaSEmailBackend(fail_silently=False).send_messages([msg])
        self.assertIn("ZOHO_CPAAS_API_KEY", str(ctx.exception))
        mock_client_cls.assert_not_called()

        with self.assertLogs("api.services.zeptomail_backend", level="ERROR"):
            self.assertEqual(ZohoCPaaSEmailBackend(fail_silently=True).send_messages([msg]), 0)
        mock_client_cls.assert_not_called()

    def test_rejects_non_https_url_and_invalid_timeout(self):
        with self.assertRaises(ValueError):
            ZohoCPaaSEmailBackend(api_url="http://cpaas.zoho.in/v1.1/email")
        with self.assertRaises(ValueError):
            ZohoCPaaSEmailBackend(timeout=0)

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_email_service_uses_dynamic_sender_and_sanitizes_otp_logs(self, mock_client_cls):
        mock_client = _make_mock_client(return_value=_make_response(200, {}))
        mock_client_cls.return_value = mock_client

        with self.assertLogs("api.services.email_service", level="INFO") as logs:
            ok = email_service.send_email(
                to_email="candidate@example.org",
                subject="Your Verification Code: 482913 — Between AI",
                html_body="<p>Code: 482913</p>",
                text_body="Code: 482913",
            )
        self.assertTrue(ok)
        payload = mock_client.post.call_args.kwargs["json"]
        self.assertEqual(
            payload["from"],
            {"address": "support@between.indevs.in", "name": "Between AI"},
        )
        joined = "\n".join(logs.output)
        self.assertNotIn("482913", joined)
        self.assertNotIn("candidate@example.org", joined)
        self.assertNotIn(FAKE_TOKEN, joined)

        with override_settings(DEFAULT_FROM_EMAIL="Alerts <alerts@between.indevs.in>"):
            ok2 = email_service.send_email(
                to_email="candidate@example.org",
                subject="Updated sender test",
                text_body="Body",
            )
        self.assertTrue(ok2)
        payload2 = mock_client.post.call_args.kwargs["json"]
        self.assertEqual(
            payload2["from"],
            {"address": "alerts@between.indevs.in", "name": "Alerts"},
        )

    @patch("api.services.zeptomail_backend.httpx.Client")
    def test_email_service_failure_logs_are_sanitized(self, mock_client_cls):
        mock_client_cls.return_value = _make_mock_client(
            return_value=_make_response(
                401,
                {"error": {"code": "TM_4001", "message": f"bad key {FAKE_TOKEN}"}},
            )
        )
        with self.assertLogs("api.services.email_service", level="WARNING") as logs:
            ok = email_service.send_email(
                to_email="candidate@example.org",
                subject="Your Verification Code: 771122 — Between AI",
                text_body="Code: 771122",
            )
        self.assertFalse(ok)
        joined = "\n".join(logs.output)
        self.assertNotIn(FAKE_TOKEN, joined)
        self.assertNotIn("771122", joined)
        self.assertNotIn("candidate@example.org", joined)

    def test_settings_provider_selection_and_celery_alignment(self):
        env_base = os.environ.copy()
        env_base["DATABASE_URL"] = "sqlite:///tmp.db"
        env_base["JWT_SECRET"] = "test-jwt-secret-placeholder-at-least-32-bytes"
        env_base["ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"
        env_base["GEMINI_API_KEY"] = "test-gemini-placeholder"

        def _eval_settings(provider_value):
            env = env_base.copy()
            if provider_value is None:
                env.pop("EMAIL_PROVIDER", None)
            else:
                env["EMAIL_PROVIDER"] = provider_value
            return subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import os, vishleshan_backend.settings as s; "
                        "import vishleshan_backend.celery as c; "
                        "print('|'.join([s.EMAIL_PROVIDER, s.EMAIL_BACKEND, "
                        "s.DEFAULT_FROM_EMAIL, 'anymail' in s.INSTALLED_APPS and '1' or '0', "
                        "os.environ.get('DJANGO_SETTINGS_MODULE', '')]))"
                    ),
                ],
                cwd=str(BACKEND_DIR),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

        res_default = _eval_settings(None)
        self.assertEqual(res_default.returncode, 0, res_default.stderr)
        provider, backend, from_addr, has_anymail, dj_mod = res_default.stdout.strip().split("|")
        self.assertEqual(provider, "brevo")
        self.assertEqual(backend, "anymail.backends.brevo.EmailBackend")
        self.assertEqual(has_anymail, "1")
        self.assertEqual(dj_mod, "vishleshan_backend.settings")
        self.assertIn("support@between.indevs.in", from_addr)

        res_brevo = _eval_settings("brevo")
        self.assertEqual(res_brevo.returncode, 0, res_brevo.stderr)
        self.assertEqual(res_brevo.stdout.strip().split("|")[1], "anymail.backends.brevo.EmailBackend")

        res_zepto = _eval_settings("zeptomail")
        self.assertEqual(res_zepto.returncode, 0, res_zepto.stderr)
        z_provider, z_backend, _, z_has_anymail, z_dj_mod = res_zepto.stdout.strip().split("|")
        self.assertEqual(z_provider, "zeptomail")
        self.assertEqual(z_backend, BACKEND_PATH)
        self.assertEqual(z_has_anymail, "1")
        self.assertEqual(z_dj_mod, "vishleshan_backend.settings")

        res_invalid = _eval_settings("unknown_provider")
        self.assertNotEqual(res_invalid.returncode, 0)
        self.assertIn("Unsupported EMAIL_PROVIDER", res_invalid.stderr)
