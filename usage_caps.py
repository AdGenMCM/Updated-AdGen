from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from google.cloud import firestore as gc_firestore

from plan_config import get_limit, normalize_tier
from trial_policy import trial_phase, TRIAL_LIMITS


def utc_month_key(dt: Optional[datetime] = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return f"{dt.year:04d}-{dt.month:02d}"


def get_usage_period(user_doc: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    user_doc = user_doc or {}
    effective_tier, _status = get_tier_and_status(user_doc)
    tier = normalize_tier(effective_tier)

    stripe = user_doc.get("stripe") or {}
    if trial_phase(stripe) == "trialing":
        key = f"pro_trial:{stripe.get('subscriptionId')}"
        return {"periodKey": key, "periodStart": stripe.get("trialStart"),
                "periodEnd": stripe.get("trialEnd"), "periodSource": "pro_trial", "month": key}

    if tier == "free":
        return {
            "periodKey": "lifetime:free",
            "periodStart": None,
            "periodEnd": None,
            "periodSource": "lifetime",
            "month": "lifetime:free",
        }

    stripe = (user_doc or {}).get("stripe") or {}

    start = stripe.get("currentPeriodStart")
    end = stripe.get("currentPeriodEnd")

    try:
        start_i = int(start) if start is not None else None
        end_i = int(end) if end is not None else None
    except Exception:
        start_i = None
        end_i = None

    if start_i and end_i:
        return {
            "periodKey": f"stripe:{start_i}:{end_i}",
            "periodStart": start_i,
            "periodEnd": end_i,
            "periodSource": "stripe",
            "month": f"stripe:{start_i}:{end_i}",
        }

    month = utc_month_key()
    return {
        "periodKey": f"month:{month}",
        "periodStart": None,
        "periodEnd": None,
        "periodSource": "month_fallback",
        "month": month,
    }


def get_tier_and_status(
    user_doc: Dict[str, Any],
) -> Tuple[Optional[str], str]:
    user_doc = user_doc or {}
    stripe = user_doc.get("stripe") or {}

    phase = trial_phase(stripe)
    if phase == "trialing":
        return "pro_monthly", "trialing"
    if phase in {"awaiting_payment", "ended"}:
        return "free", "active"

    stripe_tier = stripe.get("tier")
    stripe_status = str(
        stripe.get("status") or ""
    ).strip().lower()

    active_statuses = {
        "active",
        "trialing",
        "past_due",
    }

    # A Stripe tier is authoritative only after Stripe confirms
    # an active subscription state.
    if stripe_tier and stripe_status in active_statuses:
        return stripe_tier, stripe_status

    # Free accounts deliberately bypass Stripe.
    firestore_tier = user_doc.get("tier")
    firestore_status = str(
        user_doc.get("subscriptionStatus") or "inactive"
    ).strip().lower()

    if stripe.get("subscriptionId") and stripe_status in {"inactive", "canceled", "unpaid", "incomplete_expired"}:
        return "free", "active"
    if firestore_tier == "free":
        return "free", firestore_status

    return firestore_tier, firestore_status


def get_effective_limit(user_doc, tier, resource):
    phase = trial_phase((user_doc or {}).get("stripe") or {})
    if phase == "trialing":
        return int(TRIAL_LIMITS.get(resource, 0))
    if phase in {"awaiting_payment", "ended"}:
        return get_limit("free", resource)
    return get_limit(tier, resource)


def _usage_ref(db: gc_firestore.Client, uid: str):
    return db.collection("usage").document(uid)


def _resource_fields(resource: str) -> tuple[str, str, str]:
    mapping = {
        "images": (
            "imageUsed",
            "bonusImageCredits",
            "bonusImageCreditsPeriodKey",
        ),
        "video_credits": (
            "videoCreditsUsed",
            "bonusVideoCredits",
            "bonusVideoCreditsPeriodKey",
        ),
        "optimizer_runs": (
            "optimizerRunsUsed",
            "bonusOptimizerRuns",
            "bonusOptimizerRunsPeriodKey",
        ),
    }

    if resource not in mapping:
        raise ValueError(f"Unsupported metered resource: {resource}")

    return mapping[resource]


def _purchased_field(resource: str) -> Optional[str]:
    return {
        "images": "purchasedImageCredits",
        "video_credits": "purchasedVideoCredits",
    }.get(resource)


def _resolve_period_scoped_bonus(
    *,
    data: Dict[str, Any],
    bonus_field: str,
    bonus_period_field: str,
    active_period_key: str,
    current_usage_period: Optional[str],
) -> tuple[int, bool]:
    """
    Return the bonus valid for the active period.

    Legacy bonus values that have no bonus-specific period key are treated as
    expired. This prevents an old admin grant from carrying into a new billing
    period after this update is deployed.
    """
    raw_bonus = int(data.get(bonus_field, 0) or 0)
    bonus_period_key = data.get(bonus_period_field)

    usage_period_matches = current_usage_period == active_period_key
    bonus_period_matches = bonus_period_key == active_period_key

    if not usage_period_matches or not bonus_period_matches:
        return 0, raw_bonus != 0 or bonus_period_key is not None

    return raw_bonus, False


def _protected_key(period):
    if period == "lifetime:free":
        return "free"
    if isinstance(period, str) and period.startswith("pro_trial:"):
        return period
    return None


def _meter_counts(data):
    return {"imageUsed": int(data.get("imageUsed", data.get("used", 0)) or 0),
            "videoCreditsUsed": int(data.get("videoCreditsUsed", 0) or 0),
            "optimizerRunsUsed": int(data.get("optimizerRunsUsed", 0) or 0)}


def _previous_counts(data, period):
    key = _protected_key(period)
    return _meter_counts((data.get("protectedPeriodUsage") or {}).get(key) or {}) if key else _meter_counts({})


def check_and_increment_resource(
    db: gc_firestore.Client,
    uid: str,
    tier: Optional[str],
    resource: str,
    amount: int = 1,
) -> Dict[str, Any]:
    if amount <= 0:
        raise ValueError("Usage increment must be greater than zero.")

    user_ref = db.collection("users").document(uid)

    used_field, bonus_field, bonus_period_field = _resource_fields(resource)
    purchased_field = _purchased_field(resource)
    ref = _usage_ref(db, uid)

    @gc_firestore.transactional
    def _tx(transaction: gc_firestore.Transaction):
        user_doc = user_ref.get(transaction=transaction).to_dict() or {}
        effective_tier, status = get_tier_and_status(user_doc)
        period = get_usage_period(user_doc)
        period_key = period["periodKey"]
        base_limit = get_effective_limit(user_doc, effective_tier, resource)
        if effective_tier != tier or status not in {"active", "trialing"}:
            return {"allowed": False, "resource": resource, "used": 0, "cap": base_limit,
                    "remaining": 0, "totalRemaining": 0, "reason": "subscription_changed", **period}
        snap = ref.get(transaction=transaction)
        data = snap.to_dict() or {}
        current_period = data.get("periodKey") or data.get("month")
        used = int(data.get(used_field, data.get("used", 0) if resource == "images" else 0) or 0)
        if current_period != period_key:
            used = _previous_counts(data, period_key)[used_field]

        bonus, stale_bonus_found = _resolve_period_scoped_bonus(
            data=data, bonus_field=bonus_field, bonus_period_field=bonus_period_field,
            active_period_key=period_key, current_usage_period=current_period,
        )
        effective_limit = base_limit + bonus
        plan_remaining = max(0, effective_limit - used)
        purchased = max(0, int(data.get(purchased_field, 0) or 0)) if purchased_field else 0
        total_available = plan_remaining + purchased

        base_update = {
            "periodKey": period_key, "periodStart": period.get("periodStart"),
            "periodEnd": period.get("periodEnd"), "periodSource": period.get("periodSource"),
            "month": period.get("month"), "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }
        if current_period != period_key:
            counts = _previous_counts(data, period_key)
            base_update.update({**counts, "used": counts["imageUsed"]})
            old_key = _protected_key(current_period)
            if old_key:
                base_update["protectedPeriodUsage"] = {**(data.get("protectedPeriodUsage") or {}), old_key: _meter_counts(data)}
            for meter in ("images", "video_credits", "optimizer_runs"):
                _, bf, pf = _resource_fields(meter)
                base_update[bf] = 0
                base_update[pf] = gc_firestore.DELETE_FIELD
        if stale_bonus_found:
            base_update[bonus_field] = 0
            base_update[bonus_period_field] = gc_firestore.DELETE_FIELD
        elif bonus > 0:
            base_update[bonus_field] = bonus
            base_update[bonus_period_field] = period_key
        else:
            base_update[bonus_field] = 0
            base_update[bonus_period_field] = gc_firestore.DELETE_FIELD

        if amount > total_available:
            update = {**base_update, used_field: used}
            if resource == "images": update["used"] = used
            transaction.set(ref, update, merge=True)
            return {
                "allowed": False, "resource": resource, "used": used, "cap": effective_limit,
                "remaining": plan_remaining, "purchasedRemaining": purchased,
                "totalRemaining": total_available, "requested": amount, "bonus": bonus, **period,
            }

        plan_charged = min(amount, plan_remaining)
        purchased_charged = amount - plan_charged
        new_used = used + plan_charged
        new_purchased = purchased - purchased_charged
        update = {**base_update, used_field: new_used}
        if resource == "images": update["used"] = new_used
        if purchased_field:
            update[purchased_field] = new_purchased
        transaction.set(ref, update, merge=True)
        return {
            "allowed": True, "resource": resource, "used": new_used, "cap": effective_limit,
            "remaining": max(0, effective_limit - new_used),
            "purchasedRemaining": new_purchased,
            "totalRemaining": max(0, effective_limit - new_used) + new_purchased,
            "charged": amount, "planCharged": plan_charged,
            "purchasedCharged": purchased_charged, "bonus": bonus, **period,
        }

    return _tx(db.transaction())


def rollback_resource(
    db: gc_firestore.Client,
    uid: str,
    resource: str,
    expected_period_key: str,
    amount: int = 1,
    *,
    plan_amount: Optional[int] = None,
    purchased_amount: int = 0,
) -> bool:
    if amount <= 0:
        return False
    used_field, _bonus_field, _bonus_period_field = _resource_fields(resource)
    purchased_field = _purchased_field(resource)
    ref = _usage_ref(db, uid)
    plan_refund = amount if plan_amount is None else max(0, int(plan_amount or 0))
    purchased_refund = max(0, int(purchased_amount or 0))

    @gc_firestore.transactional
    def _tx(transaction: gc_firestore.Transaction):
        snap = ref.get(transaction=transaction)
        data = snap.to_dict() or {}
        current_period = data.get("periodKey") or data.get("month")
        update = {"updatedAt": gc_firestore.SERVER_TIMESTAMP}
        changed = False
        if plan_refund > 0 and expected_period_key and current_period == expected_period_key:
            current_used = int(data.get(used_field, data.get("used", 0) if resource == "images" else 0) or 0)
            new_used = max(0, current_used - plan_refund)
            update[used_field] = new_used
            if resource == "images": update["used"] = new_used
            changed = True
        if plan_refund > 0 and expected_period_key != current_period and _protected_key(expected_period_key):
            archive = dict(data.get("protectedPeriodUsage") or {})
            key = _protected_key(expected_period_key)
            if key in archive:
                counts = _meter_counts(archive[key])
                counts[used_field] = max(0, counts[used_field] - plan_refund)
                archive[key] = counts
                update["protectedPeriodUsage"] = archive
                changed = True
        if purchased_refund > 0 and purchased_field:
            current_purchased = max(0, int(data.get(purchased_field, 0) or 0))
            update[purchased_field] = current_purchased + purchased_refund
            changed = True
        if changed:
            transaction.set(ref, update, merge=True)
        return changed

    return _tx(db.transaction())


def peek_resource(
    db: gc_firestore.Client,
    uid: str,
    tier: Optional[str],
    resource: str,
    user_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if user_doc is None:
        user_doc = db.collection("users").document(uid).get().to_dict() or {}

    period = get_usage_period(user_doc)
    period_key = period["periodKey"]
    base_limit = get_effective_limit(user_doc, tier, resource)

    used_field, bonus_field, bonus_period_field = _resource_fields(resource)
    ref = _usage_ref(db, uid)
    data = ref.get().to_dict() or {}
    current_period = data.get("periodKey") or data.get("month")

    if resource == "images":
        used = int(data.get(used_field, data.get("used", 0)) or 0)
    else:
        used = int(data.get(used_field, 0) or 0)

    if current_period != period_key:
        used = _previous_counts(data, period_key)[used_field]

    bonus, stale_bonus_found = _resolve_period_scoped_bonus(
        data=data,
        bonus_field=bonus_field,
        bonus_period_field=bonus_period_field,
        active_period_key=period_key,
        current_usage_period=current_period,
    )

    cap = base_limit + bonus
    purchased_field = _purchased_field(resource)
    purchased = max(0, int(data.get(purchased_field, 0) or 0)) if purchased_field else 0
    plan_remaining = max(0, cap - used)

    return {
        "resource": resource,
        "used": used,
        "cap": cap,
        "remaining": plan_remaining,
        "purchasedRemaining": purchased,
        "totalRemaining": plan_remaining + purchased,
        "bonus": bonus,
        **period,
    }


# Existing image API compatibility wrappers.
def check_and_increment_usage(
    db: gc_firestore.Client,
    uid: str,
    tier: Optional[str],
) -> Dict[str, Any]:
    return check_and_increment_resource(
        db,
        uid,
        tier,
        "images",
        1,
    )


def peek_usage(
    db: gc_firestore.Client,
    uid: str,
    tier: Optional[str],
    user_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return peek_resource(
        db,
        uid,
        tier,
        "images",
        user_doc,
    )
