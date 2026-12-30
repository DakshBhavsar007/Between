"""
2Factor SMS Service Wrapper
───────────────────────────
Provides integration with 2Factor's SMS OTP Gateway.
"""

import logging
import os
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

# Load API key from environment
TWOFACTOR_API_KEY = os.getenv("TWOFACTOR_API_KEY")

_GENERIC_SMS_UNAVAILABLE = "SMS service unavailable"
_GENERIC_INVALID_CODE = "Invalid verification code"


def mask_phone(phone: str) -> str:
    """
    Mask phone number for display privacy (e.g. ******8117).
    Do not log raw or masked phone numbers in application logs.
    """
    cleaned = "".join(filter(str.isdigit, phone))
    if len(cleaned) > 4:
        return "*" * (len(cleaned) - 4) + cleaned[-4:]
    return cleaned


def clean_phone_for_2factor(phone: str) -> str:
    """
    Format phone number as 91XXXXXXXXXX (without leading + or spaces)
    """
    cleaned = "".join(filter(str.isdigit, phone))
    if len(cleaned) == 10:
        cleaned = "91" + cleaned
    return cleaned


def _get_configured_api_key() -> str:
    if not isinstance(TWOFACTOR_API_KEY, str):
        return ""
    return TWOFACTOR_API_KEY.strip()


def _is_safe_path_segment(value: str) -> bool:
    if not value or value in (".", ".."):
        return False
    for ch in value:
        if ch in ("/", "\\", "?", "#") or ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F:
            return False
    return True


def send_otp(phone_number: str, method: str = "sms") -> dict:
    """
    Send OTP via 2Factor.in SMS Gateway using AUTOGEN (SMS) or VOICE (Call) route.

    Parameters
    ----------
    phone_number : str
        Recipient phone number
    method : str, optional
        The transmission method, either 'sms' or 'voice'. Defaults to 'sms'.

    Returns
    -------
    dict
        {"success": bool, "session_id": str, "error": str or None}
    """
    api_key = _get_configured_api_key()
    if not api_key:
        logger.warning("2Factor SMS service is not configured.")
        return {
            "success": False,
            "session_id": "",
            "error": _GENERIC_SMS_UNAVAILABLE,
        }

    if not isinstance(phone_number, str):
        return {
            "success": False,
            "session_id": "",
            "error": "Invalid phone number",
        }

    phone = clean_phone_for_2factor(phone_number)
    if not phone:
        return {
            "success": False,
            "session_id": "",
            "error": "Invalid phone number",
        }

    method_norm = "voice" if method == "voice" else "sms"
    route = "VOICE" if method_norm == "voice" else "SMS"
    encoded_key = quote(api_key, safe="")
    url = f"https://2factor.in/API/V1/{encoded_key}/{route}/{phone}/AUTOGEN"

    logger.info("Attempting 2Factor OTP dispatch (method=%s)", method_norm.upper())
    try:
        response = httpx.get(url, timeout=10.0)
        if response.status_code == 200:
            res_data = response.json()
            if isinstance(res_data, dict) and res_data.get("Status") == "Success":
                session_id = res_data.get("Details")
                if isinstance(session_id, str) and session_id.strip():
                    logger.info("2Factor OTP dispatch succeeded (method=%s)", method_norm.upper())
                    return {
                        "success": True,
                        "session_id": session_id.strip(),
                        "error": None,
                    }
            logger.error("2Factor OTP dispatch rejected by provider (method=%s)", method_norm.upper())
            return {
                "success": False,
                "session_id": "",
                "error": _GENERIC_SMS_UNAVAILABLE,
            }
        logger.error(
            "2Factor OTP dispatch failed (method=%s, status=%d)",
            method_norm.upper(),
            response.status_code,
        )
        return {
            "success": False,
            "session_id": "",
            "error": _GENERIC_SMS_UNAVAILABLE,
        }
    except Exception as e:
        logger.error(
            "2Factor OTP dispatch error (method=%s, error=%s)",
            method_norm.upper(),
            type(e).__name__,
            exc_info=False,
        )
        return {
            "success": False,
            "session_id": "",
            "error": _GENERIC_SMS_UNAVAILABLE,
        }


def verify_otp(session_id: str, otp_code: str) -> dict:
    """
    Verify OTP using 2Factor VERIFY endpoint.

    Parameters
    ----------
    session_id : str
        The OTP session ID returned by send_otp
    otp_code : str
        The OTP code submitted by the user

    Returns
    -------
    dict
        {"success": bool, "error": str or None}
    """
    api_key = _get_configured_api_key()
    if not api_key:
        logger.warning("2Factor SMS service is not configured.")
        return {
            "success": False,
            "error": _GENERIC_SMS_UNAVAILABLE,
        }

    clean_session_id = session_id.strip() if isinstance(session_id, str) else ""
    if not _is_safe_path_segment(clean_session_id):
        return {
            "success": False,
            "error": _GENERIC_INVALID_CODE,
        }

    clean_otp = otp_code.strip() if isinstance(otp_code, str) else ""
    if not clean_otp or not clean_otp.isdigit():
        return {
            "success": False,
            "error": _GENERIC_INVALID_CODE,
        }

    encoded_key = quote(api_key, safe="")
    encoded_session_id = quote(clean_session_id, safe="")
    encoded_otp = quote(clean_otp, safe="")
    url = f"https://2factor.in/API/V1/{encoded_key}/SMS/VERIFY/{encoded_session_id}/{encoded_otp}"

    logger.info("Verifying 2Factor OTP")
    try:
        response = httpx.get(url, timeout=10.0)
        if response.status_code == 200:
            res_data = response.json()
            if isinstance(res_data, dict) and res_data.get("Status") == "Success":
                logger.info("2Factor OTP verification succeeded")
                return {
                    "success": True,
                    "error": None,
                }
            logger.warning("2Factor OTP verification failed")
            return {
                "success": False,
                "error": _GENERIC_INVALID_CODE,
            }
        logger.error("2Factor OTP verification failed (status=%d)", response.status_code)
        error_msg = _GENERIC_SMS_UNAVAILABLE if response.status_code >= 500 else _GENERIC_INVALID_CODE
        return {
            "success": False,
            "error": error_msg,
        }
    except Exception as e:
        logger.error(
            "2Factor OTP verification error (error=%s)",
            type(e).__name__,
            exc_info=False,
        )
        return {
            "success": False,
            "error": _GENERIC_SMS_UNAVAILABLE,
        }
