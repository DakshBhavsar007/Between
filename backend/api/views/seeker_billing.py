import json
import logging
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from api.models import JobSeekerAccount, SeekerBillingSubscription, SubscriptionPlan
from api.services.billing_security import create_bound_order, release_billing_reservation, verify_and_consume_order
from api.views.seeker_auth import require_seeker_jwt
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

FALLBACK_SEEKER_PLANS = {
    "free": {
        "name": "Free Plan",
        "price": 0.0,
        "currency": "INR",
        "limits": {"applications": 3, "drafts": 1},
        "features": [
            "3 job applications/month",
            "1 active resume draft",
            "Standard templates"
        ]
    },
    "premium": {
        "name": "Premium Plan",
        "price": 299.0,
        "currency": "INR",
        "limits": {"applications": -1, "drafts": -1},
        "features": [
            "Unlimited applications",
            "Unlimited resume drafts",
            "Premium templates",
            "AI resume enhancer",
            "Priority visibility"
        ]
    }
}

@csrf_exempt
def get_plans(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    
    from django.core.cache import cache
    
    def load_seeker_plans():
        try:
            db_plans = SubscriptionPlan.objects.filter(target_portal="seeker", is_active=True)
            formatted = []
            for plan in db_plans:
                plan_key = plan.id.replace("seeker_", "")
                formatted.append({
                    "id": plan_key,
                    "name": plan.name,
                    "price": int(plan.price),
                    "features": plan.features
                })
            if formatted:
                return formatted
        except Exception:
            pass
        return [
            {
                "id": k,
                "name": v["name"],
                "price": int(v["price"]),
                "features": v["features"]
            }
            for k, v in FALLBACK_SEEKER_PLANS.items()
        ]

    plans_list = cache.get_or_set('seeker_billing_plans', load_seeker_plans, 300)
    return JsonResponse(success_response(plans_list))

def _resolve_seeker_plan(plan_name: str):
    if not isinstance(plan_name, str):
        return None
    plan_clean = plan_name.strip().lower().replace("seeker_", "")
    if not plan_clean or plan_clean == "free":
        return None
    plan_id = f"seeker_{plan_clean}"
    plan_db = SubscriptionPlan.objects.filter(id=plan_id, is_active=True).first()
    if plan_db:
        snapshot = {
            "id": plan_db.id,
            "name": plan_db.name,
            "price": float(plan_db.price),
            "currency": plan_db.currency,
            "limits": plan_db.limits,
            "features": plan_db.features,
        }
        return int((Decimal(str(plan_db.price)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), str(plan_db.currency or "INR").upper(), snapshot
    fb = FALLBACK_SEEKER_PLANS.get(plan_clean)
    if not fb:
        return None
    snapshot = {
        "id": f"seeker_{plan_clean}",
        "name": fb["name"],
        "price": float(fb["price"]),
        "currency": fb["currency"],
        "limits": fb["limits"],
        "features": fb["features"],
    }
    return int((Decimal(str(fb["price"])) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), str(fb.get("currency", "INR")).upper(), snapshot


@csrf_exempt
@require_seeker_jwt
def subscribe(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    seeker = request.seeker
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        raw_plan = data.get("plan")
        if not isinstance(raw_plan, str) or not raw_plan.strip():
            return JsonResponse(error_response("Invalid plan. Choose premium"), status=400)
        plan_clean = raw_plan.strip().lower().replace("seeker_", "")
        resolved = _resolve_seeker_plan(plan_clean)
        if not resolved:
            return JsonResponse(error_response("Invalid plan. Choose premium"), status=400)

        amount_paise, currency, _ = resolved
        order_payload, _key_id, err_json = create_bound_order(
            portal="seeker",
            account_id=seeker.id,
            plan_clean=plan_clean,
            amount_paise=amount_paise,
            currency=currency,
            receipt_prefix="seek",
            log_label="seeker",
        )
        if err_json is not None:
            return err_json

        return JsonResponse(success_response(order_payload))
    except Exception as e:
        logger.error("seeker subscribe failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)


@csrf_exempt
@require_seeker_jwt
def verify_payment(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    seeker = request.seeker
    try:
        data, err_resp = _parse_json_object(request)
        if err_resp is not None:
            return err_resp
        razorpay_payment_id = data.get("razorpay_payment_id")
        razorpay_order_id = data.get("razorpay_order_id")
        razorpay_signature = data.get("razorpay_signature")
        client_plan = data.get("plan")

        auth_plan, meta, verify_err = verify_and_consume_order(
            portal="seeker",
            account_id=seeker.id,
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
            client_plan=client_plan,
            resolve_plan_fn=_resolve_seeker_plan,
            log_label="seeker",
        )
        if verify_err is not None:
            return verify_err

        payment_id = razorpay_payment_id.strip()
        order_id = razorpay_order_id.strip()
        snapshot = meta.get("snapshot") if isinstance(meta, dict) else None
        prev_binding = meta.get("prev_binding") if isinstance(meta, dict) else None

        from django.utils import timezone
        from datetime import timedelta
        now = timezone.now()
        period_end = now + timedelta(days=30)

        try:
            with transaction.atomic():
                locked_seeker = JobSeekerAccount.objects.select_for_update().get(id=seeker.id)
                if SeekerBillingSubscription.objects.filter(payment_id=payment_id).exists():
                    return JsonResponse(error_response("This payment has already been processed."), status=409)
                locked_seeker.tier = auth_plan
                locked_seeker.save(update_fields=['tier'])

                sub = SeekerBillingSubscription.objects.select_for_update().filter(seeker_id=locked_seeker.id).first()
                if sub:
                    sub.plan = auth_plan
                    sub.status = "active"
                    sub.payment_id = payment_id
                    sub.plan_snapshot = snapshot
                    sub.current_period_start = now
                    sub.current_period_end = period_end
                    sub.save()
                else:
                    SeekerBillingSubscription.objects.create(
                        seeker=locked_seeker,
                        plan=auth_plan,
                        status="active",
                        payment_id=payment_id,
                        plan_snapshot=snapshot,
                        current_period_start=now,
                        current_period_end=period_end
                    )
        except Exception:
            release_billing_reservation(order_id, payment_id, prev_binding)
            raise

        return JsonResponse(success_response({"new_tier": auth_plan, "message": "Subscription activated"}))
    except Exception as e:
        logger.error("seeker verify_payment failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_seeker_jwt
def current_subscription(request):
    if request.method != "GET":
        return JsonResponse(error_response("Method not allowed"), status=405)
    seeker = request.seeker
    try:
        # Helper to resolve plan limits from DB
        def get_plan_limits(plan_id):
            p_id = f"seeker_{plan_id.replace('seeker_', '')}"
            p = SubscriptionPlan.objects.filter(id=p_id).first()
            if p:
                return p.limits
            return FALLBACK_SEEKER_PLANS.get(plan_id, FALLBACK_SEEKER_PLANS["free"])["limits"]

        sub = SeekerBillingSubscription.objects.filter(seeker_id=seeker.id).first()
        if not sub:
            return JsonResponse(success_response({
                "plan": seeker.tier,
                "status": "active",
                "limits": get_plan_limits(seeker.tier),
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
                seeker.tier = "free"
                seeker.save(update_fields=['tier'])

            delta = sub_end - now
            days_remaining = max(0, delta.days)

        active_plan = seeker.tier if sub.status == "expired" else sub.plan
        active_status = "expired" if sub.status == "expired" else sub.status
        limits = get_plan_limits(active_plan) if active_status == "expired" else (
            sub.plan_snapshot.get("limits") if (sub.plan_snapshot and isinstance(sub.plan_snapshot, dict)) else get_plan_limits(sub.plan)
        )

        return JsonResponse(success_response({
            "plan": active_plan,
            "status": active_status,
            "payment_id": sub.payment_id,
            "limits": limits,
            "days_remaining": days_remaining,
            "created_at": sub.created_at.isoformat() if sub.created_at else None
        }))
    except Exception as e:
        logger.error("seeker current_subscription failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)

@csrf_exempt
@require_seeker_jwt
def cancel_subscription(request):
    if request.method != "POST":
        return JsonResponse(error_response("Method not allowed"), status=405)
    seeker = request.seeker
    try:
        seeker.tier = "free"
        seeker.save(update_fields=['tier'])
        
        sub = SeekerBillingSubscription.objects.filter(seeker_id=seeker.id).first()
        if sub:
            sub.plan = "free"
            sub.status = "cancelled"
            sub.save()
            
        return JsonResponse(success_response({"message": "Subscription cancelled successfully"}))
    except Exception as e:
        logger.error("seeker cancel_subscription failed (%s)", type(e).__name__)
        return JsonResponse(error_response("An internal error occurred."), status=500)
