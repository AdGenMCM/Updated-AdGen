from __future__ import annotations

import time
import uuid
from urllib.parse import urlencode
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from firebase_admin import auth as firebase_auth
from google.cloud import firestore as gc_firestore

from auth_helpers import get_db
from plan_config import get_plan_config, has_feature, normalize_tier
from usage_caps import get_tier_and_status, peek_resource
from customer_intelligence.event_service import track_event

from .config import get_email_config
from .email_service import EMAIL_DELIVERIES_COLLECTION, send_email_once, _first_name
from .lifecycle_config import get_lifecycle_settings
from .pro_trial import process_trial_email
from .templates import (
    render_account_disabled_email,
    render_lifecycle_campaign_email,
    render_retention_feedback_email,
)

SUCCESS = {"succeeded", "completed", "success"}


@dataclass(frozen=True)
class Candidate:
    key: str
    category: str
    title: str
    body: str
    cta_label: str
    path: str
    priority: int
    idempotency_suffix: str = "once"


def _unix(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp())
    if hasattr(value, "timestamp"):
        try:
            return int(value.timestamp())
        except Exception:
            return None
    return None


def _query_exists(collection: str, uid: str, *, succeeded: bool = False) -> bool:
    query = get_db().collection(collection).where("uid", "==", uid).limit(10)
    for snap in query.stream():
        data = snap.to_dict() or {}
        if not succeeded or str(data.get("status") or "").lower() in SUCCESS:
            return True
    return False



def _successful_generation_times(uid: str) -> list[int]:
    """Return successful image/video generation timestamps for retention timing."""
    timestamps: list[int] = []
    db = get_db()
    for collection in ("image_jobs", "video_jobs"):
        query = db.collection(collection).where("uid", "==", uid).limit(500)
        for snap in query.stream():
            data = snap.to_dict() or {}
            if str(data.get("status") or "").lower() not in SUCCESS:
                continue
            created_at = _unix(data.get("createdAt"))
            if created_at:
                timestamps.append(created_at)
    return timestamps


def _retention_feedback_submitted(uid: str) -> bool:
    snap = get_db().collection("retention_feedback").document(uid).get()
    if not snap.exists:
        return False
    data = snap.to_dict() or {}
    return bool(data.get("reason"))


def _retention_feedback_email_sent(uid: str) -> bool:
    # Keep eligibility from repeatedly choosing a campaign whose idempotent
    # delivery already succeeded.
    query = get_db().collection(EMAIL_DELIVERIES_COLLECTION).where("uid", "==", uid)
    for snap in query.stream():
        data = snap.to_dict() or {}
        if data.get("emailKey") != "lifecycle:retention_feedback_7d:once":
            continue
        if data.get("status") == "sent":
            return True
    return False


def _create_retention_feedback_invite(uid: str, recipient: str) -> str:
    token = uuid.uuid4().hex + uuid.uuid4().hex
    now = int(time.time())
    get_db().collection("retention_feedback_invites").document(token).set(
        {
            "uid": uid,
            "recipient": recipient,
            "campaign": "retention_feedback_7d",
            "status": "active",
            "createdAt": now,
            "expiresAt": now + (90 * 86400),
        }
    )
    return token


def _brand_kit_exists(uid: str) -> bool:
    return next(iter(get_db().collection("users").document(uid).collection("brand_kits").limit(1).stream()), None) is not None


def _connection_exists(collection: str, uid: str) -> bool:
    data = get_db().collection(collection).document(uid).get().to_dict() or {}
    return str(data.get("status") or "").lower() == "connected"


def _performance_profile_exists(uid: str) -> bool:
    for collection in ("performance_intelligence_profiles", "performance_profiles", "generation_profiles"):
        snap = get_db().collection(collection).document(uid).get()
        if snap.exists:
            return True
    return False


def _sent_docs(uid: str, since: int) -> list[dict]:
    docs = []
    query = get_db().collection(EMAIL_DELIVERIES_COLLECTION).where("uid", "==", uid)
    for snap in query.stream():
        data = snap.to_dict() or {}
        if data.get("category") != "lifecycle" or data.get("status") != "sent":
            continue
        sent_at = _unix(data.get("sentAt")) or _unix(data.get("createdAt")) or 0
        if sent_at >= since:
            docs.append({**data, "_sentAt": sent_at})
    return docs


def _can_send(uid: str, now: int) -> tuple[bool, str]:
    settings = get_lifecycle_settings()
    recent = _sent_docs(uid, now - 7 * 86400)
    if sum(1 for row in recent if row["_sentAt"] >= now - 86400) >= settings.daily_cap:
        return False, "daily_cap"
    if len(recent) >= settings.weekly_cap:
        return False, "weekly_cap"
    if recent and max(row["_sentAt"] for row in recent) > now - settings.global_cooldown_hours * 3600:
        return False, "global_cooldown"
    return True, "ok"


def _purchased_balance(user_doc: dict, resource: str, state: Optional[dict] = None) -> int:
    state = state or {}
    field = "purchasedImageCredits" if resource == "images" else "purchasedVideoCredits"
    try:
        return max(0, int(state.get("purchasedRemaining", user_doc.get(field, 0)) or 0))
    except (TypeError, ValueError):
        return 0


def _campaign_already_sent(uid: str, key: str, suffix: str) -> bool:
    target = f"lifecycle:{key}:{suffix}"
    query = get_db().collection(EMAIL_DELIVERIES_COLLECTION).where("uid", "==", uid)
    for snap in query.stream():
        data = snap.to_dict() or {}
        if data.get("emailKey") == target and data.get("status") == "sent":
            return True
    return False


def _usage_candidate(uid: str, tier: str, user_doc: dict, resource: str, key: str, noun: str, path: str) -> Optional[Candidate]:
    state = peek_resource(get_db(), uid, tier, resource, user_doc)
    cap = int(state.get("cap") or 0)
    used = int(state.get("used") or 0)
    if cap <= 0:
        return None
    pct = (used / cap) * 100
    threshold = 100 if pct >= 100 else 90 if pct >= 90 else 70 if pct >= 70 else None
    if threshold is None:
        return None
    period = str(state.get("periodKey") or state.get("month") or "current")
    remaining = max(0, cap - used)
    purchased = _purchased_balance(user_doc, resource, state) if resource in {"images", "video_credits"} else 0
    # For exhausted image/video balances with no purchased credits, the dedicated
    # credit-top-up campaign is the single authoritative lifecycle message.
    # Do not also enqueue the generic 100% usage email.
    if threshold >= 100 and resource in {"images", "video_credits"} and purchased <= 0:
        return None

    title = f"You've used {threshold}% of your {noun} allowance" if threshold < 100 else f"You've reached your {noun} allowance"
    if threshold >= 100 and purchased > 0:
        body = f"You've used {used} of {cap} included {noun} for this period. You still have {purchased} purchased credit{'s' if purchased != 1 else ''} available, and purchased credits never expire."
    elif threshold >= 100 and resource in {"images", "video_credits"}:
        body = f"You've used {used} of {cap} included {noun} for this period. You can keep creating with a one-time credit pack or upgrade for more recurring capacity."
    else:
        body = f"You've used {used} of {cap} {noun} for this period. You have {remaining} included remaining. Review your usage before your next creative session."
    return Candidate(key, "usage", title, body, "View account usage", path, 95 + threshold, f"{period}:{threshold}")

def _last_sign_in(uid: str, fallback: int) -> int:
    try:
        user = firebase_auth.get_user(uid)
        value = getattr(user.user_metadata, "last_sign_in_timestamp", None)
        return int(float(value) / 1000) if value else fallback
    except Exception:
        return fallback


def _normalized_value(value: Any) -> str:
    return str(value or "").strip().lower()


def _has_workspace_access(user_doc: dict) -> bool:
    stripe = user_doc.get("stripe") or {}
    statuses = {
        _normalized_value(stripe.get("status")),
        _normalized_value(user_doc.get("subscriptionStatus")),
        _normalized_value(user_doc.get("status")),
    }
    return bool(statuses & {"active", "trialing", "past_due"})


def _has_plan_selection_marker(user_doc: dict) -> bool:
    onboarding = user_doc.get("onboarding") or {}
    stripe = user_doc.get("stripe") or {}

    marker_values = (
        user_doc.get("planSelectedAt"),
        user_doc.get("selectedPlanAt"),
        user_doc.get("freePlanSelectedAt"),
        user_doc.get("checkoutCompletedAt"),
        onboarding.get("planSelectedAt"),
        onboarding.get("planSelectionCompletedAt"),
        onboarding.get("planSelectionCompleted"),
        stripe.get("checkoutCompletedAt"),
        stripe.get("subscriptionId"),
    )
    return any(value not in (None, "", False) for value in marker_values)


def _needs_plan_selection(user_doc: dict) -> bool:
    # New ADGen profiles may already contain a default tier value before the
    # user chooses Free or a paid plan. Workspace access and explicit plan
    # selection markers are therefore safer than tier alone.
    if _has_workspace_access(user_doc):
        return False
    if _has_plan_selection_marker(user_doc):
        return False

    stripe = user_doc.get("stripe") or {}
    statuses = {
        _normalized_value(stripe.get("status")),
        _normalized_value(user_doc.get("subscriptionStatus")),
    }

    # The observed incomplete-onboarding state is inactive (or absent on older
    # profiles). Other terminal states should not receive new-user reminders.
    meaningful = {value for value in statuses if value}
    return not meaningful or meaningful <= {"inactive", "none"}


def evaluate_user(uid: str, user_doc: dict, *, now: Optional[int] = None) -> list[Candidate]:
    now = now or int(time.time())
    settings = get_lifecycle_settings()
    tier, _status = get_tier_and_status(user_doc)
    tier = normalize_tier(tier)
    plan = get_plan_config(tier)
    limits = plan.get("limits") or {}
    created = _unix(user_doc.get("createdAt")) or now
    age_days = max(0.0, (now - created) / 86400)
    image_exists = _query_exists("image_jobs", uid, succeeded=True)
    video_exists = _query_exists("video_jobs", uid, succeeded=True)
    candidates: list[Candidate] = []

    if _needs_plan_selection(user_doc):
        if settings.campaigns.get("plan_selection_72h", False) and age_days >= 3:
            candidates.append(
                Candidate(
                    "plan_selection_72h",
                    "plan_selection",
                    "Your ADGen workspace is waiting",
                    "You created your ADGen account, but one final step is still needed before you can start creating. Choose the Free plan or select the paid plan that fits your workflow.",
                    "Finish setting up my workspace",
                    "/subscribe?complete_setup=1",
                    220,
                    "once",
                )
            )
        elif settings.campaigns.get("plan_selection_24h", False) and age_days >= 1:
            candidates.append(
                Candidate(
                    "plan_selection_24h",
                    "plan_selection",
                    "Finish setting up your ADGen workspace",
                    "Your ADGen account is ready, but you still need to choose Free or a paid plan before opening your workspace.",
                    "Choose my plan",
                    "/subscribe?complete_setup=1",
                    210,
                    "once",
                )
            )

    if settings.activation_enabled:
        if settings.campaigns["first_image"] and age_days >= 1 and not image_exists:
            remaining = int(limits.get("images") or 0)
            body = f"Your workspace is ready and you still have {remaining} image generation{'s' if remaining != 1 else ''} available. Create your first campaign-ready ad in a few minutes."
            candidates.append(Candidate("first_image", "activation", "Create your first ADGen image", body, "Create my first image", "/adgenerator", 100))
        if settings.campaigns["brand_kit"] and age_days >= 3 and int(limits.get("brand_kits") or 0) > 0 and not _brand_kit_exists(uid):
            candidates.append(Candidate("brand_kit", "activation", "Keep every creative on brand", "Set up your Brand Kit once, then apply your brand identity across future image and video generations.", "Create my Brand Kit", "/brand-kit", 85))
        if settings.campaigns["first_video"] and age_days >= 5 and has_feature(tier, "video_generation") and int(limits.get("video_credits") or 0) > 0 and not video_exists:
            candidates.append(Candidate("first_video", "activation", "Turn your creative into a video ad", "Your plan includes Video Ads. Animate a product image or generate a campaign-ready marketing video from your prompt.", "Create a video ad", "/video-ads", 80))
        if settings.campaigns["google_ads"] and age_days >= 7 and (tier == "starter_monthly" or has_feature(tier, "performance_tracking")) and not _connection_exists("google_ads_connections", uid):
            candidates.append(Candidate("google_ads", "activation", "Connect Google Ads to ADGen", "Bring campaign performance into ADGen so your creative intelligence can learn from real results.", "Connect Google Ads", "/insights", 75))
        if settings.campaigns["meta_ads"] and age_days >= 8 and (tier == "starter_monthly" or has_feature(tier, "performance_tracking")) and not _connection_exists("meta_ads_connections", uid):
            candidates.append(Candidate("meta_ads", "activation", "Connect Meta Ads to ADGen", "Sync Meta campaign performance and keep your creative insights together in one workspace.", "Connect Meta Ads", "/insights", 72))
        if settings.campaigns["performance_intelligence"] and age_days >= 10 and has_feature(tier, "advanced_insights") and (image_exists or video_exists) and not _performance_profile_exists(uid):
            candidates.append(Candidate("performance_intelligence", "activation", "Let ADGen learn from your winners", "Connect or enter performance data so Performance Intelligence can identify patterns and guide future generations.", "Open Performance Intelligence", "/insights", 70))
        if settings.campaigns["optimizer_intro"] and age_days >= 12 and has_feature(tier, "optimizer") and not _query_exists("optimizer_jobs", uid, succeeded=True):
            candidates.append(Candidate("optimizer_intro", "activation", "Improve an ad with the Optimizer", "Your plan includes Ad Performance Optimization. Analyze an existing creative and generate actionable improvements.", "Try the Optimizer", "/optimizer", 68))

    if settings.usage_enabled:
        for resource, campaign_key, noun, title, cta_label in (
            ("images", "image_credit_topup", "image generations", "Keep creating with image credits", "View image credit options"),
            ("video_credits", "video_credit_topup", "video credits", "Keep creating with video credits", "View video credit options"),
        ):
            if not settings.campaigns.get(campaign_key, False) or int(limits.get(resource) or 0) <= 0:
                continue
            state = peek_resource(get_db(), uid, tier, resource, user_doc)
            cap = int(state.get("cap") or 0)
            used = int(state.get("used") or 0)
            purchased = _purchased_balance(user_doc, resource, state)
            if cap <= 0 or used < cap or purchased > 0:
                continue
            period = str(state.get("periodKey") or state.get("month") or "current")
            suffix = f"{period}:exhausted"
            if _campaign_already_sent(uid, campaign_key, suffix):
                continue
            body = f"You've used all {cap} included {noun} for this period. You now have two ways to continue: buy a one-time credit pack that never expires, or upgrade your plan for more recurring capacity and additional ADGen features."
            candidates.append(Candidate(campaign_key, "credits", title, body, cta_label, "/account", 205 if resource == "images" else 204, suffix))

        for resource, key, noun, path in (
            ("images", "image_usage", "image generations", "/account"),
            ("video_credits", "video_usage", "video credits", "/account"),
            ("optimizer_runs", "optimizer_usage", "optimizer runs", "/account"),
        ):
            if settings.campaigns[key] and int(limits.get(resource) or 0) > 0:
                candidate = _usage_candidate(uid, tier, user_doc, resource, key, noun, path)
                if candidate:
                    candidates.append(candidate)

    if settings.upgrade_enabled and tier != "business_monthly":
        image_state = peek_resource(get_db(), uid, tier, "images", user_doc)
        cap, used = int(image_state.get("cap") or 0), int(image_state.get("used") or 0)
        pct = (used / cap * 100) if cap else 0
        upgrade_key = {"free": "free_upgrade", "trial_monthly": "trial_upgrade", "starter_monthly": "starter_upgrade", "pro_monthly": "pro_upgrade"}.get(tier)
        threshold = 100 if tier in {"free", "trial_monthly"} else 90
        # At 100% image exhaustion, do not enqueue a second generic upgrade email.
        # The exhausted-credit top-up campaign (no purchased balance) or the
        # purchased-credit usage message (balance remains) owns that state.
        if upgrade_key and settings.campaigns.get(upgrade_key, False) and pct >= threshold and pct < 100:
            period = str(image_state.get("periodKey") or "current")
            candidates.append(Candidate(upgrade_key, "upgrade", "Keep creating without interruption", "You're approaching your current image allowance. Upgrade for recurring monthly capacity and additional ADGen features, or use a one-time credit pack when you only need extra generations.", "Compare plans", "/subscribe?upgrade=1", 130, f"{period}:{threshold}"))

    # One-time retention research for users who have actually created.
    # This is based on successful generation activity rather than sign-in activity,
    # because a user who logs in but does not create is still valuable retention feedback.
    generation_times = _successful_generation_times(uid)
    if (
        settings.campaigns.get("retention_feedback_7d", False)
        and generation_times
        and now - max(generation_times) >= 7 * 86400
        and not _retention_feedback_submitted(uid)
        and not _retention_feedback_email_sent(uid)
    ):
        candidates.append(
            Candidate(
                "retention_feedback_7d",
                "feedback",
                "What stopped you from creating another ad?",
                "You recently created something with ADGen. One quick answer would help us understand what prevented another creative session.",
                "Share feedback",
                "/feedback/retention",
                160,
                "once",
            )
        )

    if settings.reengagement_enabled:
        last_seen = _last_sign_in(uid, created)
        inactive_days = max(0, int((now - last_seen) / 86400))
        retention_pending = any(item.key == "retention_feedback_7d" for item in candidates)
        for days in (90, 45, 21, 7):
            key = f"inactive_{days}_days"
            if days == 7 and retention_pending:
                continue
            if inactive_days >= days and settings.campaigns.get(key, False):
                candidates.append(Candidate(key, "reengagement", "Your ADGen workspace is ready when you are", "Return to your creative workspace and continue building campaign-ready images, videos, and copy with the features included in your plan.", "Return to ADGen", "/dashboard", 20 + days, "once"))
                break

    return sorted(candidates, key=lambda item: item.priority, reverse=True)


def send_candidate(uid: str, recipient: str, display_name: str, tier: str, candidate: Candidate, *, bypass_cooldown: bool = False, test_mode: bool = False) -> dict:
    now = int(time.time())
    if not bypass_cooldown:
        allowed, reason = _can_send(uid, now)
        if not allowed:
            return {"sent": False, "skipped": True, "reason": reason, "campaign": candidate.key}
    config = get_email_config()
    invite_token = None
    if candidate.key == "retention_feedback_7d" and not test_mode:
        invite_token = _create_retention_feedback_invite(uid, recipient)
        option_urls = {}
        for reason in ("no_need", "results", "complexity", "missing_feature", "pricing", "other"):
            query = urlencode({"token": invite_token, "reason": reason})
            option_urls[reason] = f"{config.app_url}/feedback/retention?{query}"
        subject, html = render_retention_feedback_email(
            first_name=_first_name(display_name, recipient),
            option_urls=option_urls,
        )
    else:
        subject, html = render_lifecycle_campaign_email(
            campaign_key=candidate.key,
            first_name=_first_name(display_name, recipient),
            title=candidate.title,
            body=candidate.body,
            cta_label=candidate.cta_label,
            cta_url=f"{config.app_url}{candidate.path}",
            tier=tier,
        )
    email_key = f"lifecycle:{candidate.key}:{candidate.idempotency_suffix}"
    if test_mode:
        email_key = f"test:{email_key}:{now}"
    result = send_email_once(uid=uid, recipient=recipient, email_key=email_key, category="test" if test_mode else "lifecycle", subject=subject, html=html, metadata={"campaign": candidate.key, "category": candidate.category, "plan": tier, "schemaVersion": 1, "reason": candidate.key, "testMode": test_mode})
    if (
        result.get("sent")
        and not result.get("skipped")
        and not test_mode
        and candidate.category != "plan_selection"
    ):
        try:
            track_event(get_db(), uid, "email.sent.lifecycle", event_id=f"email:{candidate.key}:{uid}:{candidate.idempotency_suffix}", metadata={"campaign": candidate.key, "category": candidate.category, "plan": tier, "deliveryId": result.get("deliveryId")}, source="email_engine")
        except Exception as error:
            print("[EMAIL LIFECYCLE] Event tracking failed:", repr(error), flush=True)
    return {**result, "campaign": candidate.key}



def send_account_disabled_notice(
    uid: str,
    recipient: str,
    display_name: str,
    *,
    test_mode: bool = False,
) -> dict:
    config = get_email_config()
    subject, html = render_account_disabled_email(
        first_name=_first_name(display_name, recipient),
        support_email=config.reply_to,
    )

    email_key = f"account_disabled:{uid}"
    category = "account_status"

    if test_mode:
        email_key = f"test:{email_key}:{int(time.time())}"
        category = "test"

    result = send_email_once(
        uid=uid,
        recipient=recipient,
        email_key=email_key,
        category=category,
        subject=subject,
        html=html,
        metadata={
            "campaign": "account_disabled",
            "category": "account_status",
            "schemaVersion": 1,
            "reason": "terms_violation",
            "testMode": test_mode,
        },
    )

    if result.get("sent") and not result.get("skipped") and not test_mode:
        try:
            track_event(
                get_db(),
                uid,
                "email.sent.account_disabled",
                event_id=f"email:account_disabled:{uid}",
                metadata={
                    "campaign": "account_disabled",
                    "category": "account_status",
                    "deliveryId": result.get("deliveryId"),
                },
                source="email_engine",
            )
        except Exception as error:
            print(
                "[EMAIL LIFECYCLE] Disabled-account event tracking failed:",
                repr(error),
                flush=True,
            )

    return {
        **result,
        "campaign": "account_disabled",
        "reason": result.get("reason") or "firebase_user_disabled",
    }


def process_user(
    uid: str,
    user_doc: dict,
    *,
    campaign_key: Optional[str] = None,
    bypass_cooldown: bool = False,
    test_mode: bool = False,
) -> dict:
    settings = get_lifecycle_settings()

    recipient = str(user_doc.get("email") or "").strip()
    auth_display_name = ""
    auth_user = None

    try:
        auth_user = firebase_auth.get_user(uid)
        if not recipient:
            recipient = str(auth_user.email or "").strip()
        auth_display_name = str(auth_user.display_name or "").strip()
    except Exception as error:
        print(
            f"[EMAIL LIFECYCLE] Firebase Auth lookup failed for {uid}: "
            f"{error!r}",
            flush=True,
        )

    firestore_display_name = " ".join(
        filter(
            None,
            [
                user_doc.get("firstName"),
                user_doc.get("lastName"),
            ],
        )
    ).strip()

    display_name = str(
        user_doc.get("displayName")
        or firestore_display_name
        or auth_display_name
    ).strip()

    if auth_user is not None and bool(auth_user.disabled):
        if not recipient:
            return {
                "sent": False,
                "skipped": True,
                "reason": "missing_email_disabled_account",
                "campaign": "account_disabled",
            }

        if not settings.disabled_notice_enabled and not test_mode:
            return {
                "sent": False,
                "skipped": True,
                "reason": "firebase_user_disabled",
                "campaign": "account_disabled",
            }

        return send_account_disabled_notice(
            uid,
            recipient,
            display_name,
            test_mode=test_mode,
        )

    if not recipient:
        return {
            "sent": False,
            "skipped": True,
            "reason": "missing_email",
        }

    trial_result = process_trial_email(uid, user_doc, recipient, display_name,
                                       test_mode=test_mode, campaign_key=campaign_key)
    if trial_result is not None:
        return trial_result

    if not settings.enabled and not test_mode:
        return {
            "sent": False,
            "skipped": True,
            "reason": "lifecycle_disabled",
        }

    candidates = evaluate_user(uid, user_doc)

    if campaign_key:
        candidates = [
            item
            for item in candidates
            if item.key == campaign_key
        ]

    if not candidates:
        return {
            "sent": False,
            "skipped": True,
            "reason": "no_eligible_campaign",
        }

    tier, _ = get_tier_and_status(user_doc)

    return send_candidate(
        uid,
        recipient,
        display_name,
        normalize_tier(tier),
        candidates[0],
        bypass_cooldown=bypass_cooldown,
        test_mode=test_mode,
    )

def run_lifecycle_batch(*, limit: Optional[int] = None) -> dict:
    settings = get_lifecycle_settings()
    scan_limit = min(limit or settings.scan_limit, settings.scan_limit)
    stats = {"scanned": 0, "sent": 0, "skipped": 0, "failed": 0, "results": []}
    for snap in get_db().collection("users").limit(scan_limit).stream():
        stats["scanned"] += 1
        try:
            result = process_user(snap.id, snap.to_dict() or {})
            stats["sent" if result.get("sent") and not result.get("skipped") else "skipped"] += 1
            if len(stats["results"]) < 50:
                stats["results"].append({"uid": snap.id, **result})
        except Exception as error:
            stats["failed"] += 1
            print(f"[EMAIL LIFECYCLE] User {snap.id} failed: {error!r}", flush=True)
    return stats
