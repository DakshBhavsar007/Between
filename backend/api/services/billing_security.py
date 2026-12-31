"""
Centralized billing order binding, Razorpay verification, and replay protection.

Migration-free security controls:
- Fails closed (HTTP 503) when Razorpay credentials or Redis order/replay store
  are unavailable. Zero silent `order_mock_*` fallbacks.
- Binds every order to (portal, account_id, plan, amount_paise, currency) both in
  Razorpay order `notes` and in Redis (`billing_order:{order_id}`, 24h TTL).
- Verifies payment signature strictly via Razorpay SDK / HMAC-SHA256 `compare_digest`.
- Fetches authoritative order (and payment when supported) from Razorpay before
  activating any subscription; NEVER trusts client-supplied plan/amount/currency/account.
- Rejects cross-account, cross-portal, mismatched-plan/amount/currency, uncaptured,
  and replayed `order_id` / `payment_id` requests (`403`/`400`/`409`).
- Cross-checks existing `payment_id` across ALL 3 subscription tables inside the
  caller's transaction.

Schema limitation (documented for future additive migration):
- Existing DB models (`BillingSubscription`, `CompanyBillingSubscription`,
  `SeekerBillingSubscription`) lack a `PaymentOrder` ledger table and lack a
  unique DB constraint on `payment_id` or an `order_id` column.
- Durable replay protection across a complete Redis flush requires an additive
  `PaymentOrder` migration (not introduced in Phase 3J).
"""

import hashlib
import hmac
import json
import logging
import os

from django.http import JsonResponse

from api import decorators as _decorators
from api.models import (
    BillingSubscription,
    CompanyBillingSubscription,
    SeekerBillingSubscription,
)
from models.schemas import error_response

logger = logging.getLogger(__name__)

BILLING_ORDER_TTL_SECONDS = 86400  # 24 hours
BILLING_PAYMENT_CONSUMED_TTL_SECONDS = 90 * 86400  # 90 days


def get_razorpay_keys() -> tuple[str, str]:
    key_id = (os.getenv("RAZORPAY_KEY_ID") or "").strip()
    key_secret = (os.getenv("RAZORPAY_KEY_SECRET") or "").strip()
    return key_id, key_secret


def _order_key(order_id: str) -> str:
    return f"billing_order:{order_id}"


def _payment_consumed_key(payment_id: str) -> str:
    return f"billing_payment_consumed:{payment_id}"


def _order_consumed_key(order_id: str) -> str:
    return f"billing_order_consumed:{order_id}"


def release_billing_reservation(order_id: str, payment_id: str, prev_binding=None) -> None:
    """Best-effort rollback of Redis consume locks if the caller's DB commit fails."""
    try:
        rc = _decorators.redis_client
        rc.delete(_payment_consumed_key(payment_id))
        rc.delete(_order_consumed_key(order_id))
        if prev_binding is not None:
            rc.setex(_order_key(order_id), BILLING_ORDER_TTL_SECONDS, json.dumps(prev_binding))
    except Exception as exc:
        logger.error("billing reservation release failed (%s)", type(exc).__name__)


def _decode_json_val(raw):
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        return json.loads(raw)
    return None


def _get_razorpay_client(key_id: str, key_secret: str):
    import razorpay
    return razorpay.Client(auth=(key_id, key_secret))


def _verify_signature(client, order_id: str, payment_id: str, signature: str, key_secret: str) -> bool:
    """Verify Razorpay payment signature strictly without bypassing mismatches."""
    if not isinstance(signature, str) or not signature.strip():
        return False
    sig = signature.strip()

    # Check HMAC-SHA256 directly using Razorpay's official algorithm
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(key_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False

    # Also invoke SDK verifier if available; any error fails closed.
    if client is not None and hasattr(client, "utility"):
        try:
            client.utility.verify_payment_signature({
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": sig,
            })
        except Exception:
            return False
    return True


def create_bound_order(
    *,
    portal: str,
    account_id,
    plan_clean: str,
    amount_paise: int,
    currency: str = "INR",
    receipt_prefix: str = "ord",
    log_label: str = "billing",
):
    """Create a Razorpay order bound to the authenticated account and plan.

    Returns (order_payload_dict, key_id, error_response_or_None).
    Never emits mock orders when keys are missing or gateway fails.
    """
    key_id, key_secret = get_razorpay_keys()
    if not key_id or not key_secret:
        return None, "", JsonResponse(
            error_response("Payment service is temporarily unavailable."),
            status=503,
        )

    acct_str = str(account_id)
    curr = str(currency or "INR").strip().upper()
    notes = {
        "portal": portal,
        "account_id": acct_str,
        "plan": plan_clean,
        "amount_paise": str(int(amount_paise)),
        "currency": curr,
    }

    try:
        client = _get_razorpay_client(key_id, key_secret)
        order = client.order.create({
            "amount": int(amount_paise),
            "currency": curr,
            "receipt": f"{receipt_prefix}_{acct_str[:8]}",
            "notes": notes,
        })
    except Exception as exc:
        logger.warning("%s subscribe payment gateway error (%s)", log_label, type(exc).__name__)
        return None, "", JsonResponse(error_response("Payment gateway error."), status=400)

    order_id = order.get("id") if isinstance(order, dict) else None
    if not isinstance(order_id, str) or not order_id.strip() or order_id.startswith("order_mock_"):
        logger.warning("%s subscribe received invalid gateway order ID", log_label)
        return None, "", JsonResponse(error_response("Payment gateway error."), status=502)

    binding = {
        "order_id": order_id,
        "portal": portal,
        "account_id": acct_str,
        "plan": plan_clean,
        "amount_paise": int(amount_paise),
        "currency": curr,
        "consumed": False,
    }
    try:
        _decorators.redis_client.setex(
            _order_key(order_id),
            BILLING_ORDER_TTL_SECONDS,
            json.dumps(binding),
        )
    except Exception as exc:
        logger.error("%s order binding store unavailable (%s)", log_label, type(exc).__name__)
        return None, "", JsonResponse(
            error_response("Payment service is temporarily unavailable."),
            status=503,
        )

    return {
        "order_id": order_id,
        "amount": int(amount_paise),
        "currency": curr,
        "razorpay_key_id": key_id,
    }, key_id, None


def verify_and_consume_order(
    *,
    portal: str,
    account_id,
    razorpay_order_id,
    razorpay_payment_id,
    razorpay_signature,
    client_plan,
    resolve_plan_fn,
    log_label: str = "billing",
):
    """Strictly verify payment signature, account ownership, plan, amount, currency, and replay state.

    `resolve_plan_fn(plan_name)` must return `(amount_paise, currency, snapshot_dict)` or `None`.
    Returns `(authoritative_plan, snapshot_dict, error_response_or_None)`.
    """
    if not all(isinstance(v, str) and v.strip() for v in (razorpay_order_id, razorpay_payment_id, razorpay_signature)):
        return None, None, JsonResponse(
            error_response("Missing required verification parameters"),
            status=400,
        )

    order_id = razorpay_order_id.strip()
    payment_id = razorpay_payment_id.strip()
    signature = razorpay_signature.strip()
    acct_str = str(account_id)

    if order_id.startswith("order_mock_") or payment_id.startswith("pay_mock_"):
        return None, None, JsonResponse(error_response("Invalid payment order"), status=400)

    key_id, key_secret = get_razorpay_keys()
    if not key_secret or not key_id:
        return None, None, JsonResponse(
            error_response("Payment verification is temporarily unavailable."),
            status=503,
        )

    # 1. Fail-closed Redis check for payment/order replay & stored order binding
    try:
        if _decorators.redis_client.exists(_payment_consumed_key(payment_id)):
            return None, None, JsonResponse(
                error_response("This payment has already been processed."),
                status=409,
            )
        if _decorators.redis_client.exists(_order_consumed_key(order_id)):
            return None, None, JsonResponse(
                error_response("This payment order has already been consumed."),
                status=409,
            )
        raw_binding = _decorators.redis_client.get(_order_key(order_id))
    except Exception as exc:
        logger.error("%s verification store unavailable (%s)", log_label, type(exc).__name__)
        return None, None, JsonResponse(
            error_response("Payment verification is temporarily unavailable."),
            status=503,
        )

    binding = None
    if raw_binding is not None:
        try:
            binding = _decode_json_val(raw_binding)
        except Exception:
            binding = None
        if not isinstance(binding, dict):
            return None, None, JsonResponse(error_response("Invalid payment order state"), status=400)
        if binding.get("consumed"):
            return None, None, JsonResponse(
                error_response("This payment order has already been consumed."),
                status=409,
            )
        if binding.get("portal") != portal or binding.get("account_id") != acct_str:
            return None, None, JsonResponse(
                error_response("Payment order does not belong to this account."),
                status=403,
            )

    # 2. Verify cryptographic signature before contacting gateway or mutating state
    try:
        client = _get_razorpay_client(key_id, key_secret)
    except Exception:
        client = None

    if not _verify_signature(client, order_id, payment_id, signature, key_secret):
        return None, None, JsonResponse(error_response("Invalid payment signature"), status=400)

    if client is None:
        return None, None, JsonResponse(
            error_response("Payment verification is temporarily unavailable."),
            status=503,
        )

    # 3. Fetch authoritative order (and payment) from Razorpay
    try:
        remote_order = client.order.fetch(order_id)
    except Exception as exc:
        logger.warning("%s order fetch failed (%s)", log_label, type(exc).__name__)
        return None, None, JsonResponse(error_response("Unable to verify payment order."), status=400)

    if not isinstance(remote_order, dict) or str(remote_order.get("id") or "") != order_id:
        return None, None, JsonResponse(error_response("Invalid payment order"), status=400)

    notes = remote_order.get("notes") if isinstance(remote_order.get("notes"), dict) else {}
    note_portal = str(notes.get("portal") or "").strip().lower()
    note_account = str(notes.get("account_id") or "").strip()
    note_plan = str(notes.get("plan") or "").strip().lower()

    if note_portal != portal or note_account != acct_str:
        return None, None, JsonResponse(
            error_response("Payment order does not belong to this account."),
            status=403,
        )

    if binding is not None and binding.get("plan") and str(binding["plan"]).strip().lower() != note_plan:
        return None, None, JsonResponse(error_response("Payment order plan mismatch."), status=400)

    if isinstance(client_plan, str) and client_plan.strip():
        normalized_client_plan = client_plan.strip().lower().replace(f"{portal}_", "")
        if normalized_client_plan != note_plan:
            return None, None, JsonResponse(error_response("Payment plan mismatch."), status=400)

    plan_resolved = resolve_plan_fn(note_plan)
    if not plan_resolved:
        return None, None, JsonResponse(error_response("Invalid subscription plan"), status=400)
    expected_amount_paise, expected_currency, snapshot = plan_resolved

    try:
        order_amount = int(remote_order.get("amount"))
    except (TypeError, ValueError):
        return None, None, JsonResponse(error_response("Invalid payment amount"), status=400)
    order_currency = str(remote_order.get("currency") or "").strip().upper()

    if order_amount != int(expected_amount_paise) or order_currency != str(expected_currency).upper():
        return None, None, JsonResponse(error_response("Payment amount or currency mismatch."), status=400)

    if binding is not None:
        if int(binding.get("amount_paise", -1)) != order_amount or str(binding.get("currency") or "").upper() != order_currency:
            return None, None, JsonResponse(error_response("Payment order mismatch."), status=400)

    # Verify payment record matches order, amount, currency, and captured/authorized state
    try:
        remote_payment = client.payment.fetch(payment_id)
    except Exception as exc:
        logger.warning("%s payment fetch failed (%s)", log_label, type(exc).__name__)
        return None, None, JsonResponse(error_response("Unable to verify payment details."), status=400)

    if not isinstance(remote_payment, dict):
        return None, None, JsonResponse(error_response("Invalid payment details."), status=400)
    if str(remote_payment.get("order_id") or "") != order_id:
        return None, None, JsonResponse(error_response("Payment does not match order."), status=400)
    try:
        pay_amount = int(remote_payment.get("amount"))
    except (TypeError, ValueError):
        return None, None, JsonResponse(error_response("Invalid payment amount."), status=400)
    pay_currency = str(remote_payment.get("currency") or "").strip().upper()
    pay_status = str(remote_payment.get("status") or "").strip().lower()
    if pay_amount != int(expected_amount_paise) or pay_currency != str(expected_currency).upper():
        return None, None, JsonResponse(error_response("Payment amount or currency mismatch."), status=400)
    if pay_status != "captured":
        return None, None, JsonResponse(error_response("Payment has not been captured."), status=400)

    # 4. Cross-table DB replay check (prevents reusing a payment_id across portals/accounts)
    if (
        BillingSubscription.objects.filter(payment_id=payment_id).exists()
        or CompanyBillingSubscription.objects.filter(payment_id=payment_id).exists()
        or SeekerBillingSubscription.objects.filter(payment_id=payment_id).exists()
    ):
        return None, None, JsonResponse(
            error_response("This payment has already been processed."),
            status=409,
        )

    # 5. Reserve BOTH order_id and payment_id atomically via Redis SET NX.
    # On failure or if caller's DB commit fails, caller invokes release_billing_reservation().
    acquired_order = False
    acquired_payment = False
    try:
        rc = _decorators.redis_client
        acquired_order = bool(rc.set(
            _order_consumed_key(order_id),
            json.dumps({"portal": portal, "account_id": acct_str, "payment_id": payment_id}),
            nx=True,
            ex=BILLING_PAYMENT_CONSUMED_TTL_SECONDS,
        ))
        if not acquired_order:
            return None, None, JsonResponse(
                error_response("This payment order has already been consumed."),
                status=409,
            )
        acquired_payment = bool(rc.set(
            _payment_consumed_key(payment_id),
            json.dumps({"portal": portal, "account_id": acct_str, "order_id": order_id}),
            nx=True,
            ex=BILLING_PAYMENT_CONSUMED_TTL_SECONDS,
        ))
        if not acquired_payment:
            rc.delete(_order_consumed_key(order_id))
            return None, None, JsonResponse(
                error_response("This payment has already been processed."),
                status=409,
            )
        consumed_binding = dict(binding or {
            "order_id": order_id,
            "portal": portal,
            "account_id": acct_str,
            "plan": note_plan,
            "amount_paise": int(expected_amount_paise),
            "currency": str(expected_currency).upper(),
        })
        consumed_binding["consumed"] = True
        consumed_binding["payment_id"] = payment_id
        rc.setex(_order_key(order_id), BILLING_ORDER_TTL_SECONDS, json.dumps(consumed_binding))
    except Exception as exc:
        if acquired_order:
            try:
                _decorators.redis_client.delete(_order_consumed_key(order_id))
            except Exception:
                pass
        if acquired_payment:
            try:
                _decorators.redis_client.delete(_payment_consumed_key(payment_id))
            except Exception:
                pass
        logger.error("%s replay reservation failed (%s)", log_label, type(exc).__name__)
        return None, None, JsonResponse(
            error_response("Payment verification is temporarily unavailable."),
            status=503,
        )

    return note_plan, {"snapshot": snapshot, "prev_binding": binding}, None
