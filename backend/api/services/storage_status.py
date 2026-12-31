"""
Proctoring Storage Readiness & Bitrate-Derived Quota Helpers
────────────────────────────────────────────────────────────
Provides honest runtime status when Cloudflare R2 credentials are not configured
so unrelated platform features never crash, plus dynamic recording quota math
derived from actual bitrate and assessment duration.
"""

import math
from typing import Dict, List

from django.conf import settings

REQUIRED_R2_VARS = (
    "R2_ENDPOINT_URL",
    "R2_BUCKET_NAME",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
)


def get_r2_storage_status() -> Dict[str, object]:
    """Return non-secret readiness status for Cloudflare R2 recording storage."""
    backend = (getattr(settings, "PROCTORING_STORAGE_BACKEND", "r2") or "r2").strip().lower()
    missing: List[str] = []
    for var in REQUIRED_R2_VARS:
        value = (getattr(settings, var, "") or "").strip()
        if not value:
            missing.append(var)

    try:
        import boto3  # noqa: F401
        boto3_installed = True
    except ImportError:
        boto3_installed = False

    if backend == "local_dev":
        is_debug = bool(getattr(settings, "DEBUG", False))
        return {
            "backend": backend,
            "configured": is_debug,
            "boto3_installed": boto3_installed,
            "bucket_name": "",
            "missing_env_vars": [] if is_debug else ["DEBUG=True (local_dev is blocked in production)"],
            "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
            "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
            "status": "local_dev_ready" if is_debug else "misconfigured",
            "message": (
                "Local development recording storage enabled (not for production)."
                if is_debug
                else "local_dev storage backend is blocked when DEBUG=False. Configure Cloudflare R2."
            ),
        }

    configured = (backend == "r2") and (len(missing) == 0) and boto3_installed
    if configured:
        status = "configured"
        message = "Cloudflare R2 private storage credentials are configured."
    elif backend != "r2":
        status = "unsupported_backend"
        message = f"Unsupported PROCTORING_STORAGE_BACKEND '{backend}'. Expected 'r2' or 'local_dev'."
    elif missing:
        status = "not_configured"
        message = (
            "Cloudflare R2 is not configured yet. Missing environment variables: "
            + ", ".join(missing)
            + ". Unrelated features and recruitment emails continue to work normally."
        )
    else:
        status = "missing_dependency"
        message = "R2 environment variables are set, but boto3 is not installed (planned for Phase 5)."

    return {
        "backend": backend,
        "configured": configured,
        "boto3_installed": boto3_installed,
        "bucket_name": (getattr(settings, "R2_BUCKET_NAME", "") or "").strip(),
        "missing_env_vars": missing,
        "global_quota_gb": float(getattr(settings, "PROCTORING_GLOBAL_QUOTA_GB", 8.0)),
        "default_retention_days": int(getattr(settings, "PROCTORING_DEFAULT_RETENTION_DAYS", 30)),
        "status": status,
        "message": message,
    }


def calculate_recording_quota(
    duration_minutes: int,
    extra_time_percent: float = 0.0,
    video_bps: int = None,
    audio_bps: int = None,
    chunk_seconds: int = None,
    safety_multiplier: float = None,
) -> Dict[str, object]:
    """
    Calculate recording byte quotas from actual bitrate and assessment duration
    (never assuming a fixed 25 MB cap fits a 30-minute assessment).
    """
    eff_duration_min = max(1.0, float(duration_minutes)) * (1.0 + max(0.0, float(extra_time_percent)) / 100.0)
    eff_duration_sec = int(math.ceil(eff_duration_min * 60.0))

    v_bps = int(video_bps if video_bps is not None else getattr(settings, "PROCTORING_VIDEO_BPS", 160000))
    a_bps = int(audio_bps if audio_bps is not None else getattr(settings, "PROCTORING_AUDIO_BPS", 32000))
    c_sec = max(5, int(chunk_seconds if chunk_seconds is not None else getattr(settings, "PROCTORING_CHUNK_SECONDS", 30)))
    mult = max(1.0, float(safety_multiplier if safety_multiplier is not None else getattr(settings, "PROCTORING_SAFETY_MULTIPLIER", 1.35)))

    total_bps = max(0, v_bps) + max(0, a_bps)
    raw_bytes = int(math.ceil((total_bps * eff_duration_sec) / 8.0))
    container_buffer_bytes = 2 * 1024 * 1024  # 2 MiB overhead buffer
    max_attempt_bytes = int(math.ceil(raw_bytes * mult)) + container_buffer_bytes

    expected_chunks = int(math.ceil(eff_duration_sec / float(c_sec)))
    raw_chunk_bytes = int(math.ceil((total_bps * c_sec) / 8.0))
    max_chunk_bytes = max(2 * 1024 * 1024, int(math.ceil(raw_chunk_bytes * 2.0)))

    return {
        "effective_duration_seconds": eff_duration_sec,
        "video_bps": v_bps,
        "audio_bps": a_bps,
        "total_bps": total_bps,
        "chunk_seconds": c_sec,
        "safety_multiplier": mult,
        "expected_chunks": expected_chunks,
        "raw_estimated_bytes": raw_bytes,
        "max_attempt_bytes": max_attempt_bytes,
        "max_attempt_mb": round(max_attempt_bytes / (1000 * 1000), 2),
        "max_chunk_bytes": max_chunk_bytes,
        "max_chunk_mb": round(max_chunk_bytes / (1000 * 1000), 2),
    }
