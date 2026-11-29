"""Pure policy for the card-required Pro trial; no new public plan tier."""
from time import time

TRIAL_DAYS = 10
TRIAL_LIMITS = {"images": 5, "video_credits": 1, "optimizer_runs": 3,
                "campaign_analyses": 10, "brand_kits": 1, "storage_bytes": 2 * 1024**3}
TRIAL_MARKER = "adgen_pro_trial"


def trial_subscription(sub):
    return bool((sub.get("metadata") or {}).get(TRIAL_MARKER) == "1"
                or sub.get("status") == "trialing")


def trial_phase(stripe_info, now=None):
    """Expired/unpaid trials must not inherit full Pro allowances."""
    now = time() if now is None else now
    status = stripe_info.get("status")
    if status != "trialing" and not stripe_info.get("isProTrial"):
        return None
    if stripe_info.get("trialPaid") is True and status in {"active", "past_due"}:
        return "converted"
    end = int(stripe_info.get("trialEnd") or 0)
    if status == "trialing" and end > now and stripe_info.get("tier") == "pro_monthly":
        return "trialing"
    return "ended" if (stripe_info.get("rawStatus") or status) in {"canceled", "incomplete_expired", "inactive"} else "awaiting_payment"


def subscription_access(sub, tier, paid, now=None):
    """Normalize a live Stripe subscription without treating a $0 invoice as payment."""
    now = time() if now is None else now
    status = sub.get("status") or "inactive"
    is_trial = trial_subscription(sub)
    if not tier:
        return "inactive", "free"
    if is_trial:
        if status == "trialing" and tier == "pro_monthly" and int(sub.get("trial_end") or 0) > now:
            return "trialing", tier
        if status in {"active", "past_due"} and paid:
            return status, tier
        return ("past_due" if status == "past_due" else "inactive"), "free"
    if status in {"active", "past_due"}:
        return status, tier
    return "inactive", "free"


def is_positive_paid_invoice(invoice):
    return (invoice.get("status") == "paid" and int(invoice.get("amount_paid") or 0) > 0
            and invoice.get("billing_reason") in {"subscription_cycle", "subscription_update", "subscription_create"})
