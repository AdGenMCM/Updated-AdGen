"""Server-side Starter analysis quota, scoped to the existing billing period."""
from hashlib import sha256
from google.cloud import firestore
from fastapi import HTTPException
from auth_helpers import get_db
from usage_caps import get_tier_and_status, get_usage_period
from trial_policy import TRIAL_LIMITS, trial_phase


def reserve_analysis(user):
    if user.get("is_admin"):
        return None
    db = get_db()
    uid = user["uid"]
    user_ref = db.collection("users").document(uid)

    @firestore.transactional
    def reserve(tx):
        data = user_ref.get(transaction=tx).to_dict() or {}
        tier, status = get_tier_and_status(data)
        if status not in {"active", "trialing"} or tier not in {"starter_monthly", "pro_monthly", "business_monthly"}:
            raise HTTPException(403, "Campaign Intelligence is unavailable on your current plan.")
        phase = trial_phase(data.get("stripe") or {})
        cap = TRIAL_LIMITS["campaign_analyses"] if phase == "trialing" else 3 if tier == "starter_monthly" else None
        if cap is None:
            return None
        period = get_usage_period(data)
        if period["periodSource"] not in {"stripe", "pro_trial"}:
            raise HTTPException(409, "Please sync your subscription before analyzing campaigns.")
        key = sha256(period["periodKey"].encode()).hexdigest()
        ref = db.collection("campaign_analysis_usage").document(uid).collection("periods").document(key)
        used = int((ref.get(transaction=tx).to_dict() or {}).get("used", 0))
        if used >= cap:
            raise HTTPException(429, detail={"message": f"You have used all {cap} campaign analyses for this period.", "upgradePath": "/account", "cap": cap, "used": used})
        tx.set(ref, {"used": used + 1, "periodKey": period["periodKey"], "updatedAt": firestore.SERVER_TIMESTAMP}, merge=True)
        return ref
    return reserve(db.transaction())


def refund_analysis(ref):
    if ref is None:
        return
    @firestore.transactional
    def refund(tx):
        used = int((ref.get(transaction=tx).to_dict() or {}).get("used", 0))
        tx.set(ref, {"used": max(0, used - 1)}, merge=True)
    refund(get_db().transaction())


def peek_analysis(db, uid, data):
    tier, status = get_tier_and_status(data)
    phase = trial_phase(data.get("stripe") or {})
    cap = TRIAL_LIMITS["campaign_analyses"] if phase == "trialing" else 3 if tier == "starter_monthly" else None
    if cap is None:
        return {"cap": None, "used": None, "remaining": None}
    period = get_usage_period(data)
    key = sha256(period["periodKey"].encode()).hexdigest()
    ref = db.collection("campaign_analysis_usage").document(uid).collection("periods").document(key)
    used = int((ref.get().to_dict() or {}).get("used", 0))
    return {"cap": cap, "used": used, "remaining": max(0, cap-used), **period}
