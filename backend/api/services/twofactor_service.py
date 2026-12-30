"""
2Factor SMS Service Wrapper
───────────────────────────
Provides integration with 2Factor's SMS OTP Gateway.
"""

import os
import logging
from urllib.parse import quote
import httpx

logger = logging.getLogger(__name__)

# Optional module-level fallback; runtime helper reads os.getenv dynamically.
TWOFACTOR_API_KEY = os.getenv("TWOFACTOR_API_KEY")


def _get_api_key() -> str:
    return (os.getenv("TWOFACTOR_API_KEY") or "").strip()


def _safe_path_segment(value: str) -> str:
    return quote(str(value or "").strip(), safe="")


def mask_phone(phone: str) -> str:
    cleaned = "".join(filter(str.isdigit, str(phone or "")))
    if len(cleaned) > 4:
        return "*" * (len(cleaned) - 4) + cleaned[-4:]
    return "****"


def clean_phone_for_2factor(phone: str) -> str:
    cleaned = "".join(filter(str.isdigit, str(phone or "")))
    if len(cleaned) == 10:
        cleaned = "91" + cleaned
    return cleaned


def send_otp(phone_number: str, method: str = "sms") -> dict:
    api_key = _get_api_key()
    if not api_key:
        logger.warning("2Factor SMS service is not configured.")
        return {
            "success": False,
            "session_id": "",
            "error": "Verification service unavailable.",
        }

    phone = clean_phone_for_2factor(phone_number)
    if not phone:
        return {
            "success": False,
            "session_id": "",
            "error": "Invalid phone number.",
        }

    channel = "VOICE" if method == "voice" else "SMS"
    url = f"https://2factor.in/API/V1/{_safe_path_segment(api_key)}/{channel}/{_safe_path_segment(phone)}/AUTOGEN"

    try:
        response = httpx.get(url, timeout=10.0)
        if response.status_code == 200:
            res_data = response.json()
            if res_data.get("Status") == "Success" and res_data.get("Details"):
                return {
                    "success": True,
                    "session_id": str(res_data.get("Details")),
                    "error": None,
                }
            logger.error("2Factor OTP dispatch rejected by provider (method=%s)", channel)
            return {
                "success": False,
                "session_id": "",
                "error": "Unable to send verification code.",
            }
        logger.error("2Factor OTP dispatch failed (method=%s, status=%d)", channel, response.status_code)
        return {
            "success": False,
            "session_id": "",
            "error": "Unable to send verification code.",
        }
    except Exception as e:
        logger.error("2Factor OTP dispatch error (method=%s, error=%s)", channel, type(e).__name__)
        return {
            "success": False,
            "session_id": "",
            "error": "Verification service unavailable.",
        }


def verify_otp(session_id: str, otp_code: str) -> dict:
    api_key = _get_api_key()
    if not api_key:
        logger.warning("2Factor SMS service is not configured.")
        return {
            "success": False,
            "error": "Verification service unavailable.",
        }

    clean_session = str(session_id or "").strip()
    clean_otp = str(otp_code or "").strip()
    if not clean_session:
        return {
            "success": False,
            "error": "Missing session ID. Please request a new verification code.",
        }
    if not clean_otp:
        return {
            "success": False,
            "error": "Invalid verification code",
        }

    url = (
        f"https://2factor.in/API/V1/{_safe_path_segment(api_key)}"
        f"/SMS/VERIFY/{_safe_path_segment(clean_session)}/{_safe_path_segment(clean_otp)}"
    )

    try:
        response = httpx.get(url, timeout=10.0)
        if response.status_code == 200:
            res_data = response.json()
            if res_data.get("Status") == "Success":
                return {
                    "success": True,
                    "error": None,
                }
            logger.warning("2Factor OTP verification failed")
            return {
                "success": False,
                "error": "Invalid verification code",
            }
        logger.error("2Factor OTP verification failed (status=%d)", response.status_code)
        return {
            "success": False,
            "error": "Invalid verification code",
        }
    except Exception as e:
        logger.error("2Factor OTP verification error (error=%s)", type(e).__name__)
        return {
            "success": False,
            "error": "Verification service unavailable.",
        }
