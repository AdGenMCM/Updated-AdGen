from typing import Optional

from fastapi import HTTPException

from plan_config import get_plan_config, has_feature
from trial_policy import trial_phase, TRIAL_LIMITS


def require_feature(tier: Optional[str], feature: str, message: str) -> None:
    if not has_feature(tier, feature):
        raise HTTPException(
            status_code=403,
            detail={
                "message": message,
                "upgradePath": "/account",
                "requiredFeature": feature,
            },
        )


def require_optimizer(tier: Optional[str]) -> None:
    require_feature(
        tier,
        "optimizer",
        "Ad Performance Optimization is available on Starter, Pro, and Business plans.",
    )


def require_pro_or_business(tier: Optional[str]) -> None:
    require_feature(
        tier,
        "performance_tracking",
        "This feature is available on Pro and Business plans.",
    )


def require_campaign_access(tier: Optional[str]) -> None:
    if tier == "starter_monthly":
        return
    require_pro_or_business(tier)


def build_entitlements_payload(tier: Optional[str], user_doc=None) -> dict:
    plan = get_plan_config(tier)
    stripe = (user_doc or {}).get("stripe") or {}
    phase = trial_phase(stripe)
    if phase == "trialing":
        plan["limits"].update(TRIAL_LIMITS)
    plan["features"]["campaign_intelligence"] = tier in {"starter_monthly", "pro_monthly", "business_monthly"}
    plan["features"]["ad_integrations"] = plan["features"]["campaign_intelligence"]
    if tier == "starter_monthly":
        plan["limits"]["campaign_analyses"] = 3
    return {
        "tier": tier or "trial_monthly",
        "trial": {"state": phase, "start": stripe.get("trialStart"), "end": stripe.get("trialEnd"), "cancelAtPeriodEnd": bool(stripe.get("cancelAtPeriodEnd"))},
        "label": plan.get("label"),
        "monthlyPrice": plan.get("monthly_price"),
        "features": plan.get("features") or {},
        "limits": plan.get("limits") or {},
    }

