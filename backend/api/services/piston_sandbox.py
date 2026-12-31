"""
External Code Execution Service (Contained — Phase 3A.1 / Phase 3D)
───────────────────────────────────────────────────────────────────
Executes practice/interactive code ONLY via external HTTP execution providers
(Piston API with Wandbox fallback). Unsafe local Python exec() and Node.js
subprocess fallbacks are DISABLED and fail closed.

Security note: Public Piston/Wandbox endpoints are third-party, non-trusted
preview/convenience execution services ONLY and MUST NEVER be treated as an
isolated sandbox or authoritative grading evidence. Authoritative coding
submissions remain unverified pending dedicated sandbox infrastructure.

Environment controls:
- `ENABLE_EXTERNAL_CODE_EXECUTION`: **Opt-in** (`1`/`true`/`yes`/`on`).
  When unset, blank, or invalid, all outbound third-party execution requests are
  disabled and fail closed with HTTP 503 without consuming or locking attempts.
- `PISTON_API_URL` / `PISTON_API_KEY`: Optional override for self-hosted Piston.
- `WANDBOX_API_URL`: Optional override for Wandbox fallback endpoint.
"""

import base64
from collections import deque
import json
import logging
import math
import os
import re
import threading
import time
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

import requests

from api.decorators import redis_client

logger = logging.getLogger(__name__)

PISTON_API_URL = os.environ.get("PISTON_API_URL", "https://emkc.org/api/v2/piston/execute").strip()
PISTON_API_KEY = os.environ.get("PISTON_API_KEY", "").strip()
PISTON_TIMEOUT_SECONDS = 8.0

WANDBOX_API_URL = os.environ.get("WANDBOX_API_URL", "https://wandbox.org/api/compile.json").strip()
WANDBOX_TIMEOUT_SECONDS = 15.0
WANDBOX_COMPILERS = {
    "python": "cpython-3.10.15",
    "javascript": "nodejs-20.17.0",
    "js": "nodejs-20.17.0",
}

LANGUAGE_VERSIONS = {
    "python": "3.10.0",
    "javascript": "18.15.0",
    "js": "18.15.0",
}

MAX_CODE_CHARS = 50_000
MAX_CUSTOM_INPUT_CHARS = 10_000
MAX_TEST_CASES = 50
MAX_SERIALIZED_INPUTS_CHARS = 100_000
MAX_OUTPUT_CHARS = 100_000
_SAFE_FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_RESULT_MARKER = "___TEST_RESULTS___"
SANDBOX_UNAVAILABLE_MSG = "Code execution is temporarily unavailable. Please try again later."

_LOCAL_RL_LOCK = threading.Lock()
_LOCAL_RL_BUCKETS: Dict[str, deque] = {}


class SandboxUnavailableError(RuntimeError):
    """Raised when no safe external code execution provider is available."""


class SandboxRateLimitError(SandboxUnavailableError):
    """Raised when execution rate limit is exceeded."""


def _acquire_local_rate_token(bucket_key: str, max_per_minute: int) -> bool:
    """Thread-safe in-memory sliding-window fallback when Redis is unavailable (fail-closed)."""
    now = time.monotonic()
    window_start = now - 60.0
    with _LOCAL_RL_LOCK:
        q = _LOCAL_RL_BUCKETS.get(bucket_key)
        if q is None:
            q = deque()
            _LOCAL_RL_BUCKETS[bucket_key] = q
        while q and q[0] <= window_start:
            q.popleft()
        if len(q) >= max_per_minute:
            return False
        q.append(now)
        # Keep map bounded if many distinct keys pass through without Redis.
        if len(_LOCAL_RL_BUCKETS) > 1000:
            stale = [k for k, v in _LOCAL_RL_BUCKETS.items() if not v or v[-1] <= window_start]
            for k in stale:
                _LOCAL_RL_BUCKETS.pop(k, None)
        return True


def _is_external_execution_enabled() -> bool:
    """Opt-in feature gate for third-party preview execution (unset/invalid = disabled)."""
    raw = os.environ.get("ENABLE_EXTERNAL_CODE_EXECUTION", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _is_valid_provider_url(url: str) -> bool:
    """Validate configured external execution endpoint URL without logging secrets."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    return parsed.scheme in ("https", "http") and bool(parsed.netloc)


def _call_wandbox_sandbox(runner_script: str, lang_key: str) -> Tuple[bool, str, str]:
    """
    Fallback non-trusted preview execution service using Wandbox API when Piston
    is unavailable. Never logs candidate code, inputs, URLs, provider bodies, or
    raw execution output.
    """
    if not _is_valid_provider_url(WANDBOX_API_URL):
        logger.warning("Wandbox provider URL is invalid or unconfigured (details redacted).")
        return False, "", "Wandbox execution unavailable"

    compiler = WANDBOX_COMPILERS.get(lang_key, "cpython-3.10.15")
    payload = {
        "compiler": compiler,
        "code": runner_script,
    }
    try:
        resp = requests.post(
            WANDBOX_API_URL,
            json=payload,
            timeout=WANDBOX_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        if resp.status_code == 200:
            res_data = resp.json()
            if not isinstance(res_data, dict):
                logger.warning("Wandbox API returned non-object payload (details redacted).")
                return False, "", "Wandbox execution failed"
            stdout = str(res_data.get("program_output") or res_data.get("compiler_output") or "")
            stderr = str(
                res_data.get("program_error")
                or res_data.get("compiler_error")
                or res_data.get("compiler_message")
                or ""
            )
            return True, stdout, stderr
        logger.warning("Wandbox API returned HTTP %d", resp.status_code)
    except Exception as e:
        logger.warning("Wandbox sandbox execution error (%s)", type(e).__name__)
    return False, "", "Wandbox execution failed"


def acquire_execution_rate_limit(actor_key: str, max_per_minute: int = 10) -> bool:
    """Per-actor rate limit (attempt/seeker) with fail-closed local fallback."""
    current_minute = int(time.time() // 60)
    safe_actor = (actor_key or "anonymous")[:128]
    redis_key = f"sandbox:actor:{safe_actor}:{current_minute}"
    try:
        count = redis_client.incr(redis_key)
        if count == 1:
            redis_client.expire(redis_key, 60)
        return count <= max_per_minute
    except Exception as e:
        logger.warning("Redis actor rate limiter unavailable (%s); using local window", type(e).__name__)
        return _acquire_local_rate_token(f"actor:{safe_actor}", max_per_minute)


def acquire_piston_token_distributed(max_per_minute: int = 15) -> bool:
    """
    Global distributed rate limiter with fail-closed local fallback.
    Ensures total external execution requests stay within `max_per_minute`.
    """
    current_minute = int(time.time() // 60)
    key = f"piston:rate:{current_minute}"
    try:
        count = redis_client.incr(key)
        if count == 1:
            redis_client.expire(key, 60)
        if count > max_per_minute:
            logger.warning("Piston distributed rate limit reached (%d/%d)", count, max_per_minute)
            return False
        return True
    except Exception as e:
        logger.warning("Redis rate limiter unavailable (%s); using local window", type(e).__name__)
        return _acquire_local_rate_token("global:piston", max_per_minute)


def compare_output(actual: Any, expected: Any) -> bool:
    """
    Float-tolerant, structure-aware output comparison helper.
    """
    if actual == expected:
        return True

    # Try numeric float comparison
    try:
        if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
            return math.isclose(float(actual), float(expected), abs_tol=1e-5)
    except Exception:
        pass

    # Deep comparison for list/dict
    if isinstance(actual, (list, dict)) and isinstance(expected, (list, dict)):
        try:
            return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)
        except Exception:
            pass

    # String comparison stripping trailing whitespace
    if isinstance(actual, str) and isinstance(expected, str):
        return actual.strip() == expected.strip()

    return False


def _local_python_fallback(*args, **kwargs):
    """
    DISABLED (Phase 3A.1 Security Containment):
    In-process exec() of untrusted candidate code inside the Django host is forbidden.
    """
    raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)


def _local_js_fallback(*args, **kwargs):
    """
    DISABLED (Phase 3A.1 Security Containment):
    Host Node.js subprocess execution of untrusted candidate code is forbidden.
    """
    raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)


def execute_in_piston(
    code: str,
    language: str,
    test_cases: List[Dict[str, Any]],
    func_name: str = None,
    call_code_override: str = None,
    is_custom_run: bool = False,
    actor_key: str = None,
) -> Tuple[bool, List[Dict[str, Any]], str, str, float, int]:
    """
    Executes candidate code via external HTTP provider only (Piston, then Wandbox).
    Fails closed with SandboxUnavailableError / SandboxRateLimitError whenever no
    external provider succeeds. Local exec() / node subprocess fallbacks are disabled.

    Never logs candidate code, test inputs, stdout, or stderr.

    Returns:
      (all_passed, run_results, user_stdout, user_stderr, elapsed_seconds, peak_memory_kb)
    """
    if not isinstance(code, str) or not code.strip():
        raise ValueError("Code must be a non-empty string.")
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(f"Code exceeds maximum allowed length ({MAX_CODE_CHARS} characters).")

    lang_key = (language or "").lower().strip()
    if lang_key not in LANGUAGE_VERSIONS:
        raise ValueError("Unsupported language.")

    if func_name is not None and not _SAFE_FUNC_NAME_RE.fullmatch(str(func_name)):
        raise ValueError("Invalid function name.")

    if not isinstance(test_cases, list) or not all(isinstance(tc, dict) for tc in test_cases):
        raise ValueError("Invalid test cases configuration.")

    if not test_cases:
        return False, [{"passed": False, "error": "No test cases configured."}], "", "", 0.0, 0
    if len(test_cases) > MAX_TEST_CASES:
        raise ValueError(f"Too many test cases (maximum {MAX_TEST_CASES}).")

    # 0. Feature gate for outbound third-party preview execution (fail-closed)
    if not _is_external_execution_enabled():
        logger.warning("External code execution disabled via ENABLE_EXTERNAL_CODE_EXECUTION; failing closed.")
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    # 1. Fail-closed rate limit checks (per-actor + global)
    if actor_key and not acquire_execution_rate_limit(actor_key):
        raise SandboxRateLimitError("Too many code execution requests. Please wait a minute and try again.")
    if not acquire_piston_token_distributed():
        raise SandboxRateLimitError("Code execution rate limit reached. Please wait a moment and try again.")

    # 2. Build Batched Script for external provider (base64-encoded inputs prevent quote breakout)
    inputs = [tc.get("input") for tc in test_cases]
    inputs_json = json.dumps(inputs)
    if len(inputs_json) > MAX_SERIALIZED_INPUTS_CHARS:
        raise ValueError("Test case inputs exceed maximum allowed size.")
    inputs_b64 = base64.b64encode(inputs_json.encode("utf-8")).decode("ascii")

    if lang_key == "python":
        call_expr = call_code_override if call_code_override else (f"{func_name}(**inp)" if func_name else "None")
        non_dict_call = f"{func_name}(inp) if '{func_name}' in globals() else {call_expr}" if func_name else call_expr
        runner_script = f"""
import base64
import json
import sys

# User submitted code
{code}

inputs = json.loads(base64.b64decode("{inputs_b64}").decode("utf-8"))
results = []

for idx, inp in enumerate(inputs):
    try:
        if isinstance(inp, dict):
            res = {call_expr}
        else:
            res = {non_dict_call}
        results.append({{"success": True, "output": res}})
    except Exception as e:
        results.append({{"success": False, "error": str(e)}})

print("{_RESULT_MARKER}")
print(json.dumps({{"results": results, "peak_memory_bytes": 0}}))
"""

    elif lang_key in ["javascript", "js"]:
        call_expr = call_code_override if call_code_override else (f"{func_name}(...Object.values(inp))" if func_name else "null")
        array_call_expr = call_code_override if call_code_override else (f"{func_name}(inp)" if func_name else "null")
        js_scalar_check = f"else if (typeof {func_name} !== 'undefined') {{ res = {func_name}(inp); }}" if func_name else ""
        runner_script = f"""
// User submitted code
{code}

const inputs = JSON.parse(Buffer.from("{inputs_b64}", "base64").toString("utf8"));
const results = [];

for (let idx = 0; idx < inputs.length; idx++) {{
    const inp = inputs[idx];
    try {{
        let res;
        if (Array.isArray(inp)) {{
            res = {array_call_expr};
        }} else if (typeof inp === 'object' && inp !== null) {{
            res = {call_expr};
        }} {js_scalar_check} else {{
            res = {call_expr};
        }}
        results.push({{success: true, output: res}});
    }} catch (e) {{
        results.push({{success: false, error: e.message}});
    }}
}}

console.log("{_RESULT_MARKER}");
console.log(JSON.stringify({{results: results, peak_memory_bytes: 0}}));
"""

    # 3. Call Piston API (non-trusted preview provider)
    piston_version = LANGUAGE_VERSIONS[lang_key]
    payload = {
        "language": "python" if lang_key == "python" else "javascript",
        "version": piston_version,
        "files": [{"name": f"main.{'py' if lang_key == 'python' else 'js'}", "content": runner_script}],
        "run_timeout": 10000,
    }

    start_time = time.perf_counter()
    stdout = ""
    stderr = ""
    resp_success = False

    headers = {}
    if PISTON_API_KEY:
        headers["Authorization"] = PISTON_API_KEY

    if _is_valid_provider_url(PISTON_API_URL):
        try:
            resp = requests.post(
                PISTON_API_URL,
                json=payload,
                headers=headers,
                timeout=PISTON_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            if resp.status_code == 200:
                resp_json = resp.json()
                run_output = resp_json.get("run", {}) if isinstance(resp_json, dict) else {}
                if not isinstance(run_output, dict):
                    run_output = {}
                stdout = str(run_output.get("stdout") or "")
                stderr = str(run_output.get("stderr") or "")
                if (
                    _RESULT_MARKER in stdout
                    and "OCI runtime error" not in stderr
                    and "Resource temporarily unavailable" not in stderr
                ):
                    resp_success = True
                else:
                    logger.warning("Piston API returned invalid or error output (details redacted).")
            else:
                logger.warning("Piston API returned HTTP %d — trying Wandbox fallback", resp.status_code)
        except Exception as http_err:
            logger.warning("Piston API connection failed (%s) — trying Wandbox fallback", type(http_err).__name__)
    else:
        logger.warning("Piston provider URL is invalid or unconfigured — trying Wandbox fallback")

    if not resp_success:
        wand_ok, stdout, stderr = _call_wandbox_sandbox(runner_script, lang_key)
        if (
            wand_ok
            and _RESULT_MARKER in stdout
            and "OCI runtime error" not in stderr
            and "Resource temporarily unavailable" not in stderr
        ):
            resp_success = True

    # Phase 3A.1 / 3D: Fail closed — never execute untrusted code on the Django host.
    if not resp_success:
        logger.warning("External code execution providers unavailable; failing closed (local fallbacks disabled).")
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    elapsed_seconds = time.perf_counter() - start_time

    if _RESULT_MARKER not in stdout:
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    # Split from the right so candidate stdout containing the marker cannot spoof runner results.
    parts = stdout.rsplit(_RESULT_MARKER, 1)
    user_stdout = parts[0].strip()[:MAX_OUTPUT_CHARS]
    stderr = stderr[:MAX_OUTPUT_CHARS]

    try:
        result_payload = json.loads(parts[1].strip())
    except Exception:
        logger.warning("External provider returned malformed JSON result payload (details redacted).")
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    if not isinstance(result_payload, dict):
        logger.warning("External provider returned non-object result payload (details redacted).")
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    outputs = result_payload.get("results", [])
    if not isinstance(outputs, list) or not all(isinstance(out, dict) for out in outputs):
        logger.warning("External provider returned invalid results list (details redacted).")
        raise SandboxUnavailableError(SANDBOX_UNAVAILABLE_MSG)

    run_results = []
    all_passed = bool(outputs) and len(outputs) == len(test_cases)

    for idx, out in enumerate(outputs):
        tc = test_cases[idx] if idx < len(test_cases) else {}
        expected = tc.get("expected_output")

        if out.get("success"):
            actual = out.get("output")
            if is_custom_run:
                run_results.append({
                    "passed": True,
                    "input": tc.get("input"),
                    "expected": None,
                    "actual": actual
                })
            else:
                passed = compare_output(actual, expected)
                run_results.append({
                    "passed": passed,
                    "input": tc.get("input"),
                    "expected": expected,
                    "actual": actual
                })
                if not passed:
                    all_passed = False
        else:
            all_passed = False
            run_results.append({
                "passed": False,
                "input": tc.get("input"),
                "expected": expected,
                "error": out.get("error")
            })

    return all_passed, run_results, user_stdout, stderr, round(elapsed_seconds, 3), 0
