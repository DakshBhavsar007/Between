"""
SSRF-Hardened Outbound HTTPS Client (Phase 3E)
──────────────────────────────────────────────
Centralized protection for server-side outbound HTTP requests targeting
user-supplied URLs (developer webhooks, job-post URL scrapers, etc.).

Guarantees:
- Requires `https://` scheme exclusively (blocks `http://`, `file://`, `ftp://`, etc.).
- Rejects embedded userinfo (`user:pass@`), backslashes, control characters,
  whitespace in host, and non-443 ports unless explicitly allowed.
- Resolves ALL A/AAAA addresses via `socket.getaddrinfo` and rejects the target if
  zero addresses resolve or if ANY resolved address (IPv4, IPv6, or IPv4-mapped
  IPv6) is private, loopback, link-local (incl. cloud metadata 169.254.169.254),
  CGNAT (100.64.0.0/10), multicast, reserved, unspecified, documentation,
  benchmark, or site-local.
- Prevents DNS rebinding by connecting the TCP socket directly to the validated
  pinned IP address while preserving TLS SNI (`server_hostname=hostname`),
  certificate hostname verification, and the HTTP `Host` header.
- Never follows redirects.
- Enforces strict connect/read timeouts and response byte limits.
- Never logs or returns untrusted external response bodies.
"""

import http.client
import ipaddress
import json
import logging
import socket
import ssl
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_RESPONSE_BYTES = 65_536

_EXTRA_BLOCKED_NETS = (
    ipaddress.ip_network("100.64.0.0/10"),     # CGNAT / RFC 6598
    ipaddress.ip_network("192.0.0.0/24"),      # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),      # TEST-NET-1
    ipaddress.ip_network("198.18.0.0/15"),     # Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),   # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),    # TEST-NET-3
    ipaddress.ip_network("2001:db8::/32"),     # IPv6 Documentation
    ipaddress.ip_network("2001::/32"),         # Teredo tunneling (RFC 4380)
    ipaddress.ip_network("2002::/16"),         # 6to4 relay embedding IPv4 (RFC 3056)
    ipaddress.ip_network("64:ff9b::/96"),      # NAT64 well-known prefix (RFC 6052)
    ipaddress.ip_network("64:ff9b:1::/48"),    # NAT64 local-use prefix (RFC 8215)
    ipaddress.ip_network("fc00::/7"),          # IPv6 ULA
    ipaddress.ip_network("fe80::/10"),         # IPv6 Link-Local
    ipaddress.ip_network("fec0::/10"),         # Deprecated IPv6 Site-Local
)


class SSRFBlockedError(ValueError):
    """Raised when an outbound URL is malformed or resolves to a disallowed address."""


def _is_ip_allowed(raw_ip: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    ):
        return False
    for net in _EXTRA_BLOCKED_NETS:
        if ip.version == net.version and ip in net:
            return False
    return ip.is_global


def _resolve_and_validate_ips(hostname: str, port: int) -> List[str]:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError("Hostname could not be resolved.") from exc
    ips: List[str] = []
    seen = set()
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip_str = sockaddr[0]
        if ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    if not ips:
        raise SSRFBlockedError("Hostname resolved to no addresses.")
    for ip_str in ips:
        if not _is_ip_allowed(ip_str):
            raise SSRFBlockedError("Target address is not permitted.")
    return ips


def validate_outbound_https_url(
    raw_url: str,
    *,
    allowed_host_suffixes: Tuple[str, ...] = (),
    allow_non_443: bool = False,
) -> Tuple[str, str, int, List[str]]:
    """
    Validate URL syntax, require HTTPS, enforce optional host suffix allowlist,
    resolve ALL DNS records, and reject any non-global address.

    Returns (normalized_url, hostname, port, validated_ips).
    """
    if not isinstance(raw_url, str):
        raise SSRFBlockedError("URL must be a string.")
    url = raw_url.strip()
    if not url:
        raise SSRFBlockedError("URL is required.")
    if len(url) > 2048:
        raise SSRFBlockedError("URL is too long.")
    if "\\" in url or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise SSRFBlockedError("URL contains disallowed characters.")

    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError("Malformed URL.") from exc

    if parsed.scheme.lower() != "https":
        raise SSRFBlockedError("Only HTTPS URLs are permitted.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFBlockedError("Embedded URL credentials are not permitted.")
    if not hostname or any(ch.isspace() for ch in parsed.netloc):
        raise SSRFBlockedError("URL hostname is invalid.")

    norm_host = hostname.strip().rstrip(".").lower()
    if not norm_host or norm_host == "localhost" or norm_host.endswith(".localhost") or norm_host.endswith(".local"):
        raise SSRFBlockedError("Localhost and internal domains are not permitted.")

    if allowed_host_suffixes:
        allowed = tuple(s.strip().lower().lstrip(".") for s in allowed_host_suffixes if s.strip())
        if not any(norm_host == suf or norm_host.endswith(f".{suf}") for suf in allowed):
            raise SSRFBlockedError("URL host is not allowed for this endpoint.")

    target_port = 443 if port is None else int(port)
    if not allow_non_443 and target_port != 443:
        raise SSRFBlockedError("Only HTTPS port 443 is permitted.")
    if target_port < 1 or target_port > 65535:
        raise SSRFBlockedError("Invalid URL port.")

    validated_ips = _resolve_and_validate_ips(norm_host, target_port)
    return url, norm_host, target_port, validated_ips


class _PinnedHTTPSConnection(http.client.HTTPConnection):
    """Connects directly to a pre-validated IP while verifying TLS cert/SNI for hostname."""

    def __init__(self, pinned_ip: str, tls_hostname: str, port: int = 443, timeout: float = DEFAULT_TIMEOUT_SECONDS):
        super().__init__(pinned_ip, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip
        self._tls_hostname = tls_hostname
        self._port = port
        self._timeout = timeout

    def connect(self):
        raw_sock = socket.create_connection((self._pinned_ip, self._port), timeout=self._timeout)
        try:
            ctx = ssl.create_default_context()
            self.sock = ctx.wrap_socket(raw_sock, server_hostname=self._tls_hostname)
            self.sock.settimeout(self._timeout)
        except Exception:
            raw_sock.close()
            raise


def safe_pinned_https_request(
    method: str,
    raw_url: str,
    *,
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    allowed_host_suffixes: Tuple[str, ...] = (),
    allow_non_443: bool = False,
) -> Tuple[int, bytes, str]:
    """
    Execute a single HTTPS request pinned to a validated resolved IP.
    Never follows redirects, enforces timeout and response-size caps, and
    returns (status_code, body_bytes_capped, content_type).
    """
    clean_url, hostname, port, validated_ips = validate_outbound_https_url(
        raw_url,
        allowed_host_suffixes=allowed_host_suffixes,
        allow_non_443=allow_non_443,
    )
    parsed = urlparse(clean_url)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    req_headers: Dict[str, str] = {
        "Host": hostname if port == 443 else f"{hostname}:{port}",
        "Connection": "close",
    }
    if headers:
        for k, v in headers.items():
            lk = str(k).lower()
            if lk not in ("host", "connection", "content-length"):
                req_headers[str(k)] = str(v)
    if body is not None:
        req_headers["Content-Length"] = str(len(body))

    last_err: Optional[Exception] = None
    for pinned_ip in validated_ips:
        conn = _PinnedHTTPSConnection(pinned_ip, hostname, port=port, timeout=timeout)
        try:
            conn.request(method.upper(), path, body=body, headers=req_headers)
            resp = conn.getresponse()
            status_code = int(resp.status)
            content_type = str(resp.getheader("Content-Type") or "")
            raw_body = b""
            # Never follow redirects; do not read oversized bodies.
            if not (300 <= status_code < 400):
                raw_body = resp.read(max_bytes + 1)
                if len(raw_body) > max_bytes:
                    raw_body = raw_body[:max_bytes]
            return status_code, raw_body, content_type
        except Exception as exc:
            last_err = exc
        finally:
            try:
                conn.close()
            except Exception:
                pass
    raise last_err if last_err is not None else ConnectionError("Outbound request failed.")


def deliver_webhook_safe(
    webhook,
    event_type: str,
    payload: dict,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> Tuple[int, Optional[str]]:
    """
    Shared SSRF-hardened webhook delivery path for both test pings and real events.
    Re-validates DNS at delivery time, pins resolved IP, disables redirects,
    caps response size, and never returns or logs external response bodies.

    Returns (status_code, sanitized_error_msg_or_None).
    """
    body_bytes = json.dumps(payload).encode("utf-8")
    try:
        status_code, _body, _ctype = safe_pinned_https_request(
            "POST",
            webhook.url,
            body=body_bytes,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Between-Webhook/1.0",
                "X-Between-Event": str(event_type or "")[:64],
            },
            timeout=timeout,
            max_bytes=max_bytes,
        )
        if 300 <= status_code < 400:
            return status_code, "Redirects are not followed for webhooks"
        return status_code, None
    except SSRFBlockedError:
        logger.warning("Webhook delivery blocked by SSRF guard (webhook=%s)", getattr(webhook, "id", ""))
        return 0, "Webhook URL is not permitted."
    except Exception as exc:
        logger.warning("Webhook delivery failed (webhook=%s, err=%s)", getattr(webhook, "id", ""), type(exc).__name__)
        return 0, f"Delivery failed ({type(exc).__name__})"
