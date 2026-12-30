import json
import logging
from datetime import datetime
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.models import DeveloperAccount, BillingSubscription
from api.decorators import require_developer_jwt
from api.services.billing_security import create_bound_order, release_billing_reservation, verify_and_consume_order
from models.schemas import success_response, error_response
from django.db import transaction

logger = logging.getLogger(__name__)


def _parse_json_object(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    if not isinstance(data, dict):
        return None, JsonResponse(error_response("Invalid JSON body"), status=400)
    return data, None

PLAN_DETAILS = {
    "free": {
        "price_monthly": 0,
        "currency": "INR",
        "limits": {"parse": 100, "match": 50, "chat": 20, "scan": 0, "keys": 2},
        "features": [
            "100 parses/month",
            "50 matches/month",
            "0 Safety scans/month",
            "2 API keys",
            "Community support",
            "Direct upload only"
        ]
    },
    "starter": {
        "price_monthly": 2999,
        "currency": "INR",
        "limits": {"parse": 1000, "match": 500, "chat": 200, "scan": 100, "keys": 5},
        "features": [
            "1,000 parses/month",
            "500 matches/month",
            "100 Safety scans/month",
            "5 API keys",
            "Webhooks",
            "All upload methods",
            "Email support",
            "Batch processing"
        ]
    },
    "business": {
        "price_monthly": 9999,
        "currency": "INR",
        "limits": {"parse": 10000, "match": -1, "chat": -1, "scan": 1000, "keys": -1},
        "features": [
            "10,000 parses/month",
            "Unlimited matching",
            "1,000 Safety scans/month",
            "Unlimited API keys",
            "Embed widget",
            "Priority support",
            "Custom weights",
            "Advanced analytics"
        ]
    }
}

@csrf_exempt
def get_plans(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    formatted_plans = []
    for plan_id, details in PLAN_DETAILS.items():
        formatted_plans.append({
            "id": plan_id,
            "name": plan_id.capitalize(),
            "price": details["price_monthly"],
            "features": details["features"]
        })
    return JsonResponse(success_response(formatted_plans))

def _resolve_developer_plan(plan_name: str):
    if not isinstance(plan_name, str):
        return None
    plan_clean = plan_name.strip().lower().replace("developer_", "")
    if plan_clean not in PLAN_DETAILS or plan_clean == "free":
        return None
    info = PLAN_DETAILS[plan_clean]
    return int(info["price_monthly"]) * 100, str(info.get("currency", "INR")).upper(), None


@csrf_exempt
@require_developer_jwt
def subscribe(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    dev = request.developer
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_plan = data.get("plan")
        if not isinstance(raw_plan, str) or not raw_plan.strip():
            return JsonResponse(error_response("Invalid plan. Choose starter or business"), status=400)
        plan_clean = raw_plan.strip().lower().replace("developer_", "")
        resolved = _resolve_developer_plan(plan_clean)
        if not resolved:
            return JsonResponse(error_response("Invalid plan. Choose starter or business"), status=400)

        amount_paise, currency, _ = resolved
        order_payload, _key_id, err_json = create_bound_order(
            portal="developer",
            account_id=dev.id,
            plan_clean=plan_clean,
            amount_paise=amount_paise,
            currency=currency,
            receipt_prefix="vish",
            log_label="developer",
        )
        if err_json is not None:
            return err_json

        return JsonResponse(success_response(order_payload))
    except Exception as e:
        logger.error("developer subscribe failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_developer_jwt
def verify_payment(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    dev = request.developer
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        razorpay_payment_id = data.get("razorpay_payment_id")
        razorpay_order_id = data.get("razorpay_order_id")
        razorpay_signature = data.get("razorpay_signature")
        client_plan = data.get("plan")

        auth_plan, meta, verify_err = verify_and_consume_order(
            portal="developer",
            account_id=dev.id,
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
            client_plan=client_plan,
            resolve_plan_fn=_resolve_developer_plan,
            log_label="developer",
        )
        if verify_err is not None:
            return verify_err

        payment_id = razorpay_payment_id.strip()
        order_id = razorpay_order_id.strip()
        prev_binding = meta.get("prev_binding") if isinstance(meta, dict) else None

        from django.utils import timezone
        from datetime import timedelta
        now = timezone.now()
        period_end = now + timedelta(days=30)

        try:
            with transaction.atomic():
                locked_dev = DeveloperAccount.objects.select_for_update().get(id=dev.id)
                if BillingSubscription.objects.filter(payment_id=payment_id).exists():
                    return JsonResponse(error_response("This payment has already been processed."), status=409)
                locked_dev.tier = auth_plan
                locked_dev.save(update_fields=['tier'])

                sub = BillingSubscription.objects.select_for_update().filter(developer_id=locked_dev.id).first()
                if sub:
                    sub.plan = auth_plan
                    sub.status = "active"
                    sub.payment_id = payment_id
                    sub.current_period_start = now
                    sub.current_period_end = period_end
                    sub.save()
                else:
                    BillingSubscription.objects.create(
                        developer=locked_dev,
                        plan=auth_plan,
                        status="active",
                        payment_id=payment_id,
                        current_period_start=now,
                        current_period_end=period_end
                    )
        except Exception:
            release_billing_reservation(order_id, payment_id, prev_binding)
            raise

        return JsonResponse(success_response({"new_tier": auth_plan, "message": "Subscription activated"}))
    except Exception as e:
        logger.error("developer verify_payment failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_developer_jwt
def current_subscription(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    dev = request.developer
    try:
        sub = BillingSubscription.objects.filter(developer_id=dev.id).first()
        if not sub:
            return JsonResponse(success_response({
                "plan": dev.tier,
                "status": "active",
                "limits": PLAN_DETAILS.get(dev.tier, PLAN_DETAILS["free"])["limits"],
                "days_remaining": None
            }))

        from django.utils import timezone
        now = timezone.now()
        days_remaining = None

        # Check if 1 month (30 days) has passed and auto-expire
        if sub.current_period_end:
            sub_end = sub.current_period_end if sub.current_period_end.tzinfo else timezone.make_aware(sub.current_period_end)
            if now >= sub_end and sub.status == "active":
                sub.status = "expired"
                sub.save()
                dev.tier = "free"
                dev.save(update_fields=['tier'])

            delta = sub_end - now
            days_remaining = max(0, delta.days)

        active_plan = dev.tier if sub.status == "expired" else sub.plan
        active_status = "expired" if sub.status == "expired" else sub.status

        return JsonResponse(success_response({
            "plan": active_plan,
            "status": active_status,
            "payment_id": sub.payment_id,
            "limits": PLAN_DETAILS.get(active_plan, PLAN_DETAILS["free"])["limits"],
            "days_remaining": days_remaining,
            "created_at": sub.created_at.isoformat() if sub.created_at else None
        }))
    except Exception as e:
        logger.error("developer current_subscription failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_developer_jwt
def cancel_subscription(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    dev = request.developer
    try:
        dev.tier = "free"
        dev.save(update_fields=['tier'])
        
        sub = BillingSubscription.objects.filter(developer_id=dev.id).first()
        if sub:
            sub.plan = "free"
            sub.status = "cancelled"
            sub.save()
            
        return JsonResponse(success_response({"message": "Subscription cancelled successfully"}))
    except Exception as e:
        logger.error("developer cancel_subscription failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
