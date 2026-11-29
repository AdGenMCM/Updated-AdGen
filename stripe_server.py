# stripe_server.py
import os
import json
import time
import uuid
from billing_schedule import project_billing, object_id, paid_invoice_tier
from trial_policy import TRIAL_DAYS, TRIAL_MARKER, trial_subscription, subscription_access, is_positive_paid_invoice
from typing import Optional, Dict, Any

from fastapi import APIRouter, HTTPException, Request, Query, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from dotenv import load_dotenv

import stripe

from firebase_admin import firestore
from firebase_admin import auth as firebase_auth
from google.cloud import firestore as gc_firestore
from auth_helpers import get_db, get_bearer_token, verify_firebase_token
from notification_utils import create_notification
from customer_intelligence.event_service import track_event
from customer_intelligence.trial_events import subscription_milestones
from email_engine.email_service import send_credit_purchase_confirmation


stripe_router = APIRouter()


# ---------------- Env + settings ----------------
STRIPE_SECRET_KEY: Optional[str] = None
WEBHOOK_SECRET: Optional[str] = None
FRONTEND_URL: str = "http://localhost:3000"
FIREBASE_SA_PATH: Optional[str] = None

PRICE_MAP: Dict[str, str] = {}
LEGACY_PRICE_MAP: Dict[str, str] = {}
PRICE_TO_TIER: Dict[str, str] = {}
CREDIT_PRICE_MAP: Dict[str, str] = {}

CREDIT_PACKS = {
    "image_mini": {"resource": "images", "credits": 10, "price": 4.99, "name": "Image Mini"},
    "image_plus": {"resource": "images", "credits": 30, "price": 12.99, "name": "Image Plus"},
    "video_mini": {"resource": "video_credits", "credits": 3, "price": 9.99, "name": "Video Mini"},
    "video_plus": {"resource": "video_credits", "credits": 8, "price": 22.99, "name": "Video Plus"},
}


def _load_settings_from_env() -> None:
    global STRIPE_SECRET_KEY, WEBHOOK_SECRET, FRONTEND_URL, FIREBASE_SA_PATH
    global PRICE_MAP, LEGACY_PRICE_MAP, PRICE_TO_TIER, CREDIT_PRICE_MAP

    load_dotenv(override=True)

    STRIPE_SECRET_KEY = (os.getenv("STRIPE_SECRET_KEY") or "").strip()
    WEBHOOK_SECRET = (os.getenv("STRIPE_WEBHOOK_SECRET") or "").strip()
    FRONTEND_URL = (os.getenv("FRONTEND_URL") or "http://localhost:3000").rstrip("/")
    FIREBASE_SA_PATH = (os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON") or "").strip()

    price_map_json = (os.getenv("STRIPE_PRICE_MAP_JSON") or "").strip()
    legacy_price_map_json = (os.getenv("STRIPE_LEGACY_PRICE_MAP_JSON") or "{}").strip()
    credit_price_map_json = (os.getenv("STRIPE_CREDIT_PRICE_MAP_JSON") or "{}").strip()

    if not STRIPE_SECRET_KEY:
        raise RuntimeError("Missing STRIPE_SECRET_KEY")
    if not FIREBASE_SA_PATH or not os.path.exists(FIREBASE_SA_PATH):
        raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON path is missing or invalid")
    if not price_map_json:
        raise RuntimeError("Missing STRIPE_PRICE_MAP_JSON")

    try:
        PRICE_MAP = json.loads(price_map_json)
    except Exception:
        raise RuntimeError("STRIPE_PRICE_MAP_JSON must be valid JSON")

    try:
        LEGACY_PRICE_MAP = json.loads(legacy_price_map_json)
    except Exception:
        raise RuntimeError("STRIPE_LEGACY_PRICE_MAP_JSON must be valid JSON")

    try:
        CREDIT_PRICE_MAP = json.loads(credit_price_map_json)
    except Exception:
        raise RuntimeError("STRIPE_CREDIT_PRICE_MAP_JSON must be valid JSON")

    if not isinstance(CREDIT_PRICE_MAP, dict):
        raise RuntimeError("STRIPE_CREDIT_PRICE_MAP_JSON must be a JSON object")

    if not isinstance(PRICE_MAP, dict):
        raise RuntimeError("STRIPE_PRICE_MAP_JSON must be a JSON object")

    if not isinstance(LEGACY_PRICE_MAP, dict):
        raise RuntimeError("STRIPE_LEGACY_PRICE_MAP_JSON must be a JSON object")

    required = {"trial_monthly", "starter_monthly", "pro_monthly", "business_monthly"}
    missing = required - set(PRICE_MAP.keys())
    if missing:
        raise RuntimeError(f"STRIPE_PRICE_MAP_JSON missing keys: {sorted(missing)}")

    PRICE_TO_TIER = {
        str(price_id).strip(): str(tier).strip()
        for tier, price_id in PRICE_MAP.items()
        if str(price_id or "").strip() and str(tier or "").strip()
    }

    for price_id, tier in LEGACY_PRICE_MAP.items():
        normalized_price_id = str(price_id or "").strip()
        normalized_tier = str(tier or "").strip()
        if normalized_price_id and normalized_tier:
            PRICE_TO_TIER[normalized_price_id] = normalized_tier

    stripe.api_key = STRIPE_SECRET_KEY


_load_settings_from_env()



# ---------------- Models ----------------
class CheckoutPayload(BaseModel):
    email: Optional[str] = None
    tier: str
    freeTrial: bool = False


class PaidPurchaseClaimPayload(BaseModel):
    sessionId: str


class CreditCheckoutPayload(BaseModel):
    packId: str
    returnPath: Optional[str] = None


# ---------------- Helpers ----------------
def _require_authenticated_user(
    authorization: Optional[str],
) -> tuple[str, Optional[str], Dict[str, Any]]:
    token = get_bearer_token(authorization)

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization Bearer token.",
        )

    try:
        claims = verify_firebase_token(token)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired auth token.",
        )

    uid = claims.get("uid")
    email = claims.get("email")

    if not uid:
        raise HTTPException(
            status_code=401,
            detail="Invalid auth token (no uid).",
        )

    return uid, email, claims


def _get_user_stripe_customer(
    db,
    uid: str,
) -> tuple[Dict[str, Any], str]:
    user_ref = db.collection("users").document(uid)
    user_data = user_ref.get().to_dict() or {}
    stripe_info = user_data.get("stripe") or {}
    customer_id = str(stripe_info.get("customerId") or "").strip()

    if not customer_id:
        raise HTTPException(
            status_code=400,
            detail="No Stripe customer is associated with this account.",
        )

    resolved_uid = _resolve_uid_for_customer(
        db,
        customer_id,
        expected_uid=uid,
    )

    if resolved_uid and resolved_uid != uid:
        raise HTTPException(
            status_code=403,
            detail=(
                "Stripe customer ownership could not be verified for "
                "this account."
            ),
        )

    return user_data, customer_id


def _select_relevant_subscription(customer_id: str):
    subscriptions = stripe.Subscription.list(
        customer=customer_id,
        status="all",
        limit=10,
        expand=["data.items.data.price"],
    )

    items = list(subscriptions.data or [])
    active_like = {"active", "trialing", "past_due"}

    for subscription in items:
        if subscription.get("status") in active_like:
            return subscription

    return items[0] if items else None


def price_id_to_tier(price_id: Optional[str]) -> Optional[str]:
    if not price_id:
        return None
    return PRICE_TO_TIER.get(str(price_id).strip())


def extract_subscription_period(subscription: Dict[str, Any]) -> tuple[Optional[int], Optional[int]]:
    """
    Stripe may return billing period fields either on the subscription itself
    or on the first subscription item depending on API/version shape.
    """
    if not subscription:
        return None, None

    period_start = subscription.get("current_period_start")
    period_end = subscription.get("current_period_end")

    items = (subscription.get("items") or {}).get("data") or []

    if items:
        first_item = items[0] or {}

        if not period_start:
            period_start = first_item.get("current_period_start")

        if not period_end:
            period_end = first_item.get("current_period_end")

    try:
        period_start = int(period_start) if period_start else None
    except Exception:
        period_start = None

    try:
        period_end = int(period_end) if period_end else None
    except Exception:
        period_end = None

    return period_start, period_end




def _invoice_subscription_id(invoice):
    value = invoice.get("subscription") or ((invoice.get("parent") or {}).get("subscription_details") or {}).get("subscription")
    return value.get("id") if hasattr(value, "get") else value


def _trial_claim_ref(db, uid):
    return db.collection("pro_trial_claims").document(uid)


def _trial_enabled():
    return (os.getenv("ADGEN_PRO_TRIAL_ENABLED", "false").lower() == "true"
            and bool(os.getenv("ADGEN_PRO_TRIAL_PORTAL_CONFIGURATION_ID", "").strip()))


def _trial_eligible(db, uid, user_data, customer_id):
    if not _trial_enabled():
        return False
    if (_trial_claim_ref(db, uid).get().to_dict() or {}).get("consumed"):
        return False
    if (user_data.get("analytics") or {}).get("firstPaidPurchaseResolved"):
        return False
    info = user_data.get("stripe") or {}
    if info.get("subscriptionId") or info.get("proTrialUsed"):
        return False
    if customer_id and stripe.Subscription.list(customer=customer_id, status="all", limit=1).data:
        return False
    return True


def persist_subscription(db, uid, subscription, *, invoice=None):
    """One authoritative writer for webhook, checkout return and admin sync.

    For trial subscriptions, a positive paid subscription invoice is required
    before activating paid entitlements. The initial zero-dollar invoice is not proof.
    """
    sub_id = subscription.get("id")
    customer_id = subscription.get("customer")
    items = (subscription.get("items") or {}).get("data") or []
    price_id = (items[0].get("price") or {}).get("id") if items else None
    tier = price_id_to_tier(price_id)
    start, end = extract_subscription_period(subscription)
    is_trial = trial_subscription(subscription)
    ref = db.collection("users").document(uid)
    current = (ref.get().to_dict() or {}).get("stripe") or {}
    # A late deletion/invoice for an old subscription must not replace the current one.
    if current.get("subscriptionId") and current.get("subscriptionId") != sub_id:
        relevant = _select_relevant_subscription(customer_id)
        if relevant and relevant.get("id") != sub_id:
            return current
    is_trial = is_trial or (current.get("subscriptionId") == sub_id and current.get("isProTrial") is True)
    paid = bool(current.get("subscriptionId") == sub_id and current.get("trialPaid") is True)
    paid_invoice = current.get("trialPaidInvoiceId") if paid else None
    paid_tier = current.get("trialPaidTier") if paid else None
    if is_trial and not paid and subscription.get("status") == "active":
        candidates = [invoice] if invoice is not None else []
        candidates += list(stripe.Invoice.list(subscription=sub_id, status="paid", limit=100).data or [])
        for candidate in candidates:
            if candidate and _invoice_subscription_id(candidate) == sub_id and is_positive_paid_invoice(candidate):
                paid = True
                paid_invoice = candidate.get("id")
                paid_tier = paid_invoice_tier(candidate, price_id_to_tier) or tier
                break
    # Persist the original trial markers even if Stripe removes trial_start on a later update.
    if is_trial and not trial_subscription(subscription):
        subscription = dict(subscription)
        subscription["metadata"] = {**(subscription.get("metadata") or {}), TRIAL_MARKER: "1"}
    status, effective_tier = subscription_access(subscription, tier, paid)
    # A schedule is read-only billing information, not the current plan.
    try:
        billing = project_billing(subscription, tier, end, price_id_to_tier,
                                  stripe.SubscriptionSchedule.retrieve, stripe.Price.retrieve)
    except Exception as exc:
        print("BILLING SCHEDULE READ FAILED:", type(exc).__name__, flush=True)
        billing = {"billingScheduleKnown": False, "scheduledPlanChange": None,
                   "currentRecurringPrice": None, "accessEndsAt": None,
                   "subscriptionScheduleId": object_id(subscription.get("schedule"))}
    update = {**billing, "customerId": customer_id, "subscriptionId": sub_id, "status": status,
              "tier": effective_tier, "priceId": price_id, "rawStatus": subscription.get("status"),
              "currentPeriodStart": start, "currentPeriodEnd": end,
              "isProTrial": is_trial, "trialPaid": paid, "trialPaidInvoiceId": paid_invoice,
              "trialPaidTier": paid_tier,
              "trialStart": subscription.get("trial_start") or (current.get("trialStart") if current.get("subscriptionId") == sub_id and is_trial else None), "trialEnd": subscription.get("trial_end") or (current.get("trialEnd") if current.get("subscriptionId") == sub_id and is_trial else None),
              "cancelAtPeriodEnd": bool(subscription.get("cancel_at_period_end")),
              "updatedAt": firestore.SERVER_TIMESTAMP,
              "requestedTier": firestore.DELETE_FIELD,
              "tierSyncError": firestore.DELETE_FIELD if tier else "Unmapped Stripe price: " + str(price_id)}
    @gc_firestore.transactional
    def write(tx):
        old = (ref.get(transaction=tx).to_dict() or {}).get("stripe") or {}
        # Never regress confirmed conversion because of a simultaneous stale trial snapshot.
        if old.get("subscriptionId") == sub_id and old.get("trialPaid") is True and not paid:
            return old
        if is_trial:
            tx.set(_trial_claim_ref(db, uid), {"consumed": True, "subscriptionId": sub_id,
                   "customerId": customer_id, "updatedAt": firestore.SERVER_TIMESTAMP}, merge=True)
            update["proTrialUsed"] = True
        tx.set(ref, {"stripe": update}, merge=True)
        return update
    projected = write(db.transaction())
    if projected.get("subscriptionId") == sub_id and projected.get("isProTrial"):
        try:
            confirmed_invoice = None
            if projected.get("trialPaid") and projected.get("trialPaidInvoiceId"):
                confirmed_invoice = invoice if invoice and invoice.get("id") == projected["trialPaidInvoiceId"] else stripe.Invoice.retrieve(projected["trialPaidInvoiceId"])
            if confirmed_invoice and not projected.get("trialPaidTier"):
                projected = {**projected, "trialPaidTier": paid_invoice_tier(confirmed_invoice, price_id_to_tier) or projected.get("tier")}
            subscription_milestones(db, uid, projected, confirmed_invoice)
        except Exception as exc:
            print("PRO TRIAL MILESTONE ERROR:", repr(exc), flush=True)
    return projected


@stripe_router.get("/pro-trial/eligibility")
def pro_trial_eligibility(authorization: Optional[str] = Header(default=None)):
    uid, _, _ = _require_authenticated_user(authorization)
    db = get_db()
    user_data = db.collection("users").document(uid).get().to_dict() or {}
    customer_id = (user_data.get("stripe") or {}).get("customerId")
    return {"eligible": _trial_eligible(db, uid, user_data, customer_id), "days": TRIAL_DAYS}


def _reserve_checkout(db, uid, tier, free_trial):
    """Serialize subscription Checkout creation per Firebase UID, including paid checkout."""
    ref = db.collection("subscription_checkout_locks").document(uid)
    now = int(time.time())
    @gc_firestore.transactional
    def reserve(tx):
        old = ref.get(transaction=tx).to_dict() or {}
        if int(old.get("expiresAt") or 0) > now:
            if old.get("tier") == tier and bool(old.get("freeTrial")) == free_trial and old.get("sessionId"):
                return old
            raise HTTPException(409, "Another subscription checkout is already open. Complete it or wait for it to expire.")
        data = {"key": uuid.uuid4().hex, "tier": tier, "freeTrial": free_trial, "expiresAt": now + 35*60, "sessionId": None}
        tx.set(ref, data)
        return data
    return ref, reserve(db.transaction())


def _tier_label(tier: Optional[str]) -> str:
    labels = {
        "trial_monthly": "Basic",
        "starter_monthly": "Starter",
        "pro_monthly": "Pro",
        "business_monthly": "Business",
        "early_access": "Early Access",
    }
    return labels.get(str(tier or "").strip(), str(tier or "your plan"))


def _resolve_uid_for_customer(
    db,
    customer_id: Optional[str],
    *,
    expected_uid: Optional[str] = None,
) -> Optional[str]:
    """
    Resolve the Firebase owner for a Stripe customer.

    Stripe customer metadata is treated as the authoritative ownership signal.
    The Firestore stripe_customers mapping is repaired when it is stale.

    expected_uid is used only when the authenticated user's own Firestore
    document already references this exact customer ID. In that case, an empty
    Stripe metadata value can be safely repaired to the authenticated UID.
    """
    if not customer_id:
        return None

    mapping_ref = db.collection("stripe_customers").document(customer_id)
    mapping = mapping_ref.get()
    mapped_uid = (
        (mapping.to_dict() or {}).get("uid")
        if mapping.exists
        else None
    )

    try:
        customer = stripe.Customer.retrieve(customer_id)
        metadata_uid = str(
            (customer.metadata or {}).get("firebase_uid") or ""
        ).strip()

        if metadata_uid:
            if mapped_uid != metadata_uid:
                mapping_ref.set(
                    {"uid": metadata_uid},
                    merge=True,
                )
            return metadata_uid

        if expected_uid:
            stripe.Customer.modify(
                customer_id,
                metadata={"firebase_uid": expected_uid},
            )
            mapping_ref.set(
                {"uid": expected_uid},
                merge=True,
            )
            return expected_uid

        return mapped_uid
    except Exception as exc:
        print(
            "STRIPE CUSTOMER OWNERSHIP LOOKUP ERROR:",
            customer_id,
            repr(exc),
        )
        return mapped_uid


def _create_billing_notification(
    db,
    uid: Optional[str],
    *,
    event_key: str,
    title: str,
    body: str,
    notification_type: str,
    link: str = "/account",
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    if not uid:
        return

    try:
        create_notification(
            db,
            uid,
            event_key=event_key,
            title=title,
            body=body,
            notification_type=notification_type,
            link=link,
            metadata=metadata or {},
        )
    except Exception as exc:
        # Billing state must still update even if a notification write fails.
        print("STRIPE NOTIFICATION ERROR:", repr(exc))


# ---------------- Routes ----------------
@stripe_router.get("/health")
def health():
    return {"ok": True}


@stripe_router.post("/create-checkout-session")
def create_checkout_session(
    body: CheckoutPayload,
    authorization: Optional[str] = Header(default=None),
):
    """
    Create a new Stripe Checkout subscription for the authenticated user.

    Existing active subscribers must change plans through the Billing Portal,
    which prevents accidental duplicate Stripe subscriptions.
    """
    try:
        uid, token_email, _claims = _require_authenticated_user(authorization)

        allowed_checkout_tiers = {
            "trial_monthly",
            "starter_monthly",
            "pro_monthly",
            "business_monthly",
        }

        if body.tier not in allowed_checkout_tiers or body.tier not in PRICE_MAP:
            raise HTTPException(
                status_code=400,
                detail="Invalid or unavailable tier.",
            )

        if body.freeTrial and body.tier != "pro_monthly":
            raise HTTPException(400, "The free trial is available only on monthly Pro.")
        price_id = PRICE_MAP[body.tier]
        db = get_db()
        user_ref = db.collection("users").document(uid)
        user_data = user_ref.get().to_dict() or {}
        stripe_info = user_data.get("stripe") or {}
        customer_id = stripe_info.get("customerId")
        subscription_id = stripe_info.get("subscriptionId")
        subscription_status = str(stripe_info.get("status") or "").lower()

        if (
            subscription_id
            and subscription_status in {"active", "trialing", "past_due"}
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "This account already has an active subscription. "
                        "Use the secure billing portal to change plans."
                    ),
                    "code": "ACTIVE_SUBSCRIPTION_EXISTS",
                    "upgradePath": "/account?billing=1",
                },
            )

        if body.freeTrial:
            if not _trial_eligible(db, uid, user_data, customer_id):
                raise HTTPException(409, "This account is not eligible for the Pro free trial.")
        if customer_id:
            owner = _resolve_uid_for_customer(db, customer_id, expected_uid=uid)
            if owner != uid:
                raise HTTPException(403, "Stripe customer ownership could not be verified.")
            existing = _select_relevant_subscription(customer_id)
            if existing and existing.get("status") in {"active", "trialing", "past_due", "incomplete", "paused", "unpaid"}:
                raise HTTPException(409, "Manage your existing subscription in the billing portal.")
        lock_ref, lock = _reserve_checkout(db, uid, body.tier, body.freeTrial)
        if lock.get("sessionId"):
            existing_session = stripe.checkout.Session.retrieve(lock["sessionId"])
            if existing_session.get("status") == "open":
                return {"url": existing_session.get("url")}
            raise HTTPException(409, "Previous checkout is no longer open. Sync your subscription or wait for the checkout lock to expire.")
        if not customer_id:
            customer = stripe.Customer.create(
                email=body.email or token_email or None,
                metadata={"firebase_uid": uid},
                idempotency_key=f"adgen-customer:{uid}",
            )
            customer_id = customer.id
        else:
            try:
                stripe.Customer.modify(
                    customer_id,
                    metadata={"firebase_uid": uid},
                )
            except Exception:
                pass

        db.collection("stripe_customers").document(customer_id).set(
            {"uid": uid},
            merge=True,
        )

        user_ref.set(
            {
                "stripe": {
                    "customerId": customer_id,
                    "status": "pending",
                    "requestedTier": body.tier,
                }
            },
            merge=True,
        )

        subscription_data = {"metadata": {"firebase_uid": uid, "requested_tier": body.tier}}
        trial_options = {}
        if body.freeTrial:
            subscription_data["metadata"][TRIAL_MARKER] = "1"
            subscription_data.update({"trial_period_days": TRIAL_DAYS,
                "trial_settings": {"end_behavior": {"missing_payment_method": "cancel"}}})
            trial_options = {"payment_method_collection": "always", "payment_method_types": ["card"]}
        session = stripe.checkout.Session.create(
            mode="subscription",
            customer=customer_id,
            client_reference_id=uid,
            metadata={
                "firebase_uid": uid,
                "requested_tier": body.tier,
            },
            subscription_data=subscription_data,
            expires_at=int(time.time()) + 31*60,
            idempotency_key=f"adgen-checkout:{lock['key']}",
            **trial_options,
            line_items=[{"price": price_id, "quantity": 1}],
            success_url=(
                f"{FRONTEND_URL}/subscribe"
                "?success=1&session_id={{CHECKOUT_SESSION_ID}}"
            ),
            cancel_url=f"{FRONTEND_URL}/subscribe?canceled=1",
            allow_promotion_codes=not body.freeTrial,
            automatic_tax={"enabled": True},
            billing_address_collection="required",
            customer_update={"address": "auto", "shipping": "auto"},
        )

        lock_ref.set({"sessionId": session.id}, merge=True)
        return {"url": session.url}

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@stripe_router.post("/create-credit-checkout-session")
def create_credit_checkout_session(
    body: CreditCheckoutPayload,
    authorization: Optional[str] = Header(default=None),
):
    uid, token_email, _claims = _require_authenticated_user(authorization)
    pack_id = str(body.packId or "").strip()
    pack = CREDIT_PACKS.get(pack_id)
    price_id = str(CREDIT_PRICE_MAP.get(pack_id) or "").strip()
    if not pack or not price_id:
        raise HTTPException(status_code=400, detail="Invalid or unavailable credit pack.")

    db = get_db()
    user_ref = db.collection("users").document(uid)
    user_data = user_ref.get().to_dict() or {}
    stripe_info = user_data.get("stripe") or {}
    customer_id = str(stripe_info.get("customerId") or "").strip()
    if not customer_id:
        customer = stripe.Customer.create(email=token_email or None, metadata={"firebase_uid": uid})
        customer_id = customer.id
        user_ref.set({"stripe": {"customerId": customer_id}}, merge=True)
    else:
        try:
            stripe.Customer.modify(customer_id, metadata={"firebase_uid": uid})
        except Exception:
            pass
    db.collection("stripe_customers").document(customer_id).set({"uid": uid}, merge=True)

    return_path = str(body.returnPath or "/account").strip()
    if not return_path.startswith("/") or return_path.startswith("//"):
        return_path = "/account"
    separator = "&" if "?" in return_path else "?"
    session = stripe.checkout.Session.create(
        mode="payment", customer=customer_id, client_reference_id=uid,
        metadata={
            "firebase_uid": uid, "purchase_type": "credit_pack", "pack_id": pack_id,
            "resource": pack["resource"], "credits": str(pack["credits"]),
        },
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=(f"{FRONTEND_URL}{return_path}{separator}credit_success=1&credit_session_id={{CHECKOUT_SESSION_ID}}"),
        cancel_url=f"{FRONTEND_URL}{return_path}",
        automatic_tax={"enabled": True}, billing_address_collection="required",
        customer_update={"address": "auto", "shipping": "auto"},
    )
    return {"url": session.url}


def _grant_credit_pack_from_session(db, session: Dict[str, Any]) -> Dict[str, Any]:
    metadata = session.get("metadata") or {}
    if session.get("mode") != "payment" or metadata.get("purchase_type") != "credit_pack":
        return {"granted": False, "reason": "not_credit_pack"}
    if session.get("status") != "complete" or session.get("payment_status") != "paid":
        return {"granted": False, "reason": "payment_not_confirmed"}
    uid = session.get("client_reference_id") or metadata.get("firebase_uid")
    pack_id = str(metadata.get("pack_id") or "").strip()
    pack = CREDIT_PACKS.get(pack_id)
    session_id = str(session.get("id") or "").strip()
    if not uid or not pack or not session_id:
        return {"granted": False, "reason": "invalid_metadata"}
    usage_ref = db.collection("usage").document(uid)
    purchase_ref = db.collection("credit_purchases").document(session_id)
    field = "purchasedImageCredits" if pack["resource"] == "images" else "purchasedVideoCredits"

    @gc_firestore.transactional
    def _tx(transaction):
        existing = purchase_ref.get(transaction=transaction)
        if existing.exists:
            return {"granted": False, "reason": "already_granted", **(existing.to_dict() or {})}
        usage_snap = usage_ref.get(transaction=transaction)
        usage_data = usage_snap.to_dict() or {}
        current = max(0, int(usage_data.get(field, 0) or 0))
        new_balance = current + int(pack["credits"])
        transaction.set(usage_ref, {field: new_balance, "updatedAt": gc_firestore.SERVER_TIMESTAMP}, merge=True)
        purchase_data = {
            "uid": uid, "sessionId": session_id, "packId": pack_id, "resource": pack["resource"],
            "credits": int(pack["credits"]), "amount": round(int(session.get("amount_total") or 0) / 100.0, 2),
            "currency": str(session.get("currency") or "usd").upper(), "balanceAfter": new_balance,
            "createdAt": gc_firestore.SERVER_TIMESTAMP,
        }
        transaction.set(purchase_ref, purchase_data)

        # Never return Firestore SERVER_TIMESTAMP sentinels through FastAPI.
        # The sentinel is valid for the Firestore write, but it is not JSON
        # serializable and would turn an otherwise successful purchase into a
        # 500 response after the transaction had already committed.
        return {
            "granted": True,
            "uid": uid,
            "sessionId": session_id,
            "packId": pack_id,
            "resource": pack["resource"],
            "credits": int(pack["credits"]),
            "amount": purchase_data["amount"],
            "currency": purchase_data["currency"],
            "balanceAfter": new_balance,
        }
    return _tx(db.transaction())


def _resolve_credit_purchase_recipient(uid: str, session: Dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Resolve recipient/display name without trusting client-supplied checkout data."""
    db = get_db()
    user_data = db.collection("users").document(uid).get().to_dict() or {}
    recipient = str(user_data.get("email") or "").strip() or None
    display_name = str(user_data.get("displayName") or user_data.get("name") or "").strip() or None

    if not recipient:
        customer_details = session.get("customer_details") or {}
        recipient = str(customer_details.get("email") or "").strip() or None

    if not recipient:
        customer_id = session.get("customer")
        if customer_id:
            try:
                customer = stripe.Customer.retrieve(customer_id)
                recipient = str(customer.get("email") or "").strip() or None
                if not display_name:
                    display_name = str(customer.get("name") or "").strip() or None
            except Exception:
                pass

    if not recipient:
        try:
            firebase_user = firebase_auth.get_user(uid)
            recipient = str(firebase_user.email or "").strip() or None
            if not display_name:
                display_name = str(firebase_user.display_name or "").strip() or None
        except Exception:
            pass

    return recipient, display_name


def _send_credit_confirmation_after_grant(db, session: Dict[str, Any], grant: Dict[str, Any]) -> None:
    """Best-effort immediate confirmation. Email failure never rolls back paid credits."""
    metadata = session.get("metadata") or {}
    uid = str(grant.get("uid") or session.get("client_reference_id") or metadata.get("firebase_uid") or "").strip()
    session_id = str(session.get("id") or grant.get("sessionId") or "").strip()
    pack_id = str(grant.get("packId") or metadata.get("pack_id") or "").strip()
    pack = CREDIT_PACKS.get(pack_id)
    if not uid or not session_id or not pack:
        return

    # Read the persisted purchase so retries can send after a previous provider failure
    # and so the email always reflects the committed balance.
    purchase = db.collection("credit_purchases").document(session_id).get().to_dict() or {}
    balance_after = int(purchase.get("balanceAfter") or grant.get("balanceAfter") or 0)
    credits = int(purchase.get("credits") or pack.get("credits") or 0)
    amount = float(purchase.get("amount") or grant.get("amount") or 0)
    currency = str(purchase.get("currency") or grant.get("currency") or session.get("currency") or "USD").upper()

    recipient, display_name = _resolve_credit_purchase_recipient(uid, session)
    if not recipient:
        print("CREDIT PURCHASE EMAIL SKIPPED: recipient unavailable", uid, session_id, flush=True)
        return

    try:
        send_credit_purchase_confirmation(
            uid=uid,
            recipient=recipient,
            session_id=session_id,
            pack_name=pack["name"],
            resource=pack["resource"],
            credits_added=credits,
            balance_after=balance_after,
            amount=amount,
            currency=currency,
            display_name=display_name,
        )
    except Exception as exc:
        # Payment fulfillment is authoritative. Resend/provider failures must not
        # make a successful purchase appear failed or revoke credits.
        print("CREDIT PURCHASE CONFIRMATION EMAIL ERROR:", repr(exc), flush=True)


@stripe_router.post("/analytics/claim-credit-purchase")
def claim_credit_purchase(
    body: PaidPurchaseClaimPayload,
    authorization: Optional[str] = Header(default=None),
):
    uid, _email, _claims = _require_authenticated_user(authorization)
    session_id = str(body.sessionId or "").strip()
    session = stripe.checkout.Session.retrieve(session_id)
    session_uid = session.get("client_reference_id") or (session.get("metadata") or {}).get("firebase_uid")
    if session_uid != uid:
        raise HTTPException(status_code=403, detail="Checkout session does not belong to this account.")
    db = get_db()
    grant = _grant_credit_pack_from_session(db, session)
    _send_credit_confirmation_after_grant(db, session, grant)
    metadata = session.get("metadata") or {}
    pack_id = str(metadata.get("pack_id") or "")
    pack = CREDIT_PACKS.get(pack_id)
    if not pack or session.get("payment_status") != "paid":
        return {"ok": True, "track": False}

    purchase_ref = db.collection("credit_purchases").document(session_id)
    @gc_firestore.transactional
    def _claim_analytics(transaction):
        snap = purchase_ref.get(transaction=transaction)
        data = snap.to_dict() or {}
        if data.get("analyticsClaimed"):
            return False
        transaction.set(purchase_ref, {
            "analyticsClaimed": True,
            "analyticsClaimedAt": gc_firestore.SERVER_TIMESTAMP,
        }, merge=True)
        return True
    should_track = _claim_analytics(db.transaction())

    return {
        "ok": True, "track": should_track, "transactionId": session_id,
        "value": round(int(session.get("amount_total") or 0) / 100.0, 2),
        "currency": str(session.get("currency") or "usd").upper(),
        "packId": pack_id, "packName": pack["name"], "credits": pack["credits"],
        "resource": pack["resource"], "grant": grant,
    }


@stripe_router.post("/analytics/claim-first-paid-purchase")
def claim_first_paid_purchase(
    body: PaidPurchaseClaimPayload,
    authorization: Optional[str] = Header(default=None),
):
    """
    Claim the authenticated user's first successfully paid Stripe Checkout
    subscription exactly once and return a GA4 purchase payload.

    This endpoint is intentionally tied to a completed Checkout Session rather
    than recurring invoice events, so renewals and Billing Portal plan changes
    cannot create additional acquisition conversions.
    """
    try:
        uid, _email, _claims = _require_authenticated_user(authorization)
        session_id = str(body.sessionId or "").strip()

        if not session_id:
            raise HTTPException(status_code=400, detail="sessionId is required.")

        session = stripe.checkout.Session.retrieve(
            session_id,
            expand=["subscription.items.data.price"],
        )

        session_uid = (
            session.get("client_reference_id")
            or (session.get("metadata") or {}).get("firebase_uid")
        )

        if session_uid != uid:
            raise HTTPException(
                status_code=403,
                detail="Checkout session does not belong to this account.",
            )

        customer_id = session.get("customer")
        if customer_id:
            resolved_uid = _resolve_uid_for_customer(
                get_db(),
                customer_id,
                expected_uid=uid,
            )
            if resolved_uid and resolved_uid != uid:
                raise HTTPException(
                    status_code=403,
                    detail="Checkout customer ownership could not be verified.",
                )

        if session.get("mode") != "subscription":
            raise HTTPException(
                status_code=409,
                detail="Checkout session is not a subscription purchase.",
            )

        if session.get("status") != "complete" or session.get("payment_status") != "paid":
            return {
                "ok": True,
                "track": False,
                "reason": "payment_not_confirmed",
            }

        amount_total = int(session.get("amount_total") or 0)
        if amount_total <= 0:
            return {
                "ok": True,
                "track": False,
                "reason": "no_paid_amount",
            }

        subscription = session.get("subscription") or {}
        items = (subscription.get("items") or {}).get("data") or []
        price_id = None

        if items and items[0].get("price"):
            price_id = items[0]["price"].get("id")

        tier = (
            price_id_to_tier(price_id)
            or (session.get("metadata") or {}).get("requested_tier")
        )
        tier = str(tier or "").strip()

        if not tier or tier == "free":
            return {
                "ok": True,
                "track": False,
                "reason": "not_paid_plan",
            }

        currency = str(session.get("currency") or "usd").upper()
        value = round(amount_total / 100.0, 2)
        subscription_id = subscription.get("id") or session.get("subscription")
        db = get_db()
        user_ref = db.collection("users").document(uid)

        @gc_firestore.transactional
        def _claim(transaction):
            snap = user_ref.get(transaction=transaction)
            user_data = snap.to_dict() or {}
            analytics = user_data.get("analytics") or {}

            if analytics.get("firstPaidPurchaseResolved"):
                return {
                    "track": False,
                    "reason": "already_resolved",
                }

            transaction.set(
                user_ref,
                {
                    "analytics": {
                        "firstPaidPurchaseResolved": True,
                        "firstPaidPurchaseTracked": True,
                        "firstPaidPurchaseResolvedAt": firestore.SERVER_TIMESTAMP,
                        "firstPaidPurchaseSessionId": session_id,
                        "firstPaidPurchaseSubscriptionId": subscription_id,
                        "firstPaidPurchaseTier": tier,
                        "firstPaidPurchaseValue": value,
                        "firstPaidPurchaseCurrency": currency,
                    }
                },
                merge=True,
            )

            return {
                "track": True,
                "reason": "first_paid_purchase",
            }

        result = _claim(db.transaction())

        if result.get("track"):
            try:
                track_event(
                    db,
                    uid,
                    "subscription.first_paid",
                    event_id=f"stripe_purchase:{session_id}",
                    metadata={
                        "checkoutSessionId": session_id,
                        "customerId": customer_id,
                        "subscriptionId": subscription_id,
                        "tier": tier,
                        "priceId": price_id,
                        "value": value,
                        "currency": currency,
                    },
                )
            except Exception as exc:
                print("FIRST PAID PURCHASE EVENT TRACK ERROR:", repr(exc))

        return {
            "ok": True,
            **result,
            "transactionId": session_id,
            "value": value,
            "currency": currency,
            "tier": tier,
            "planName": _tier_label(tier),
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@stripe_router.post("/create-portal-session")
def create_portal_session(
    authorization: Optional[str] = Header(default=None),
):
    """Return a Billing Portal URL for the authenticated user's customer."""
    try:
        uid, _email, _claims = _require_authenticated_user(authorization)
        db = get_db()
        _user_data, customer_id = _get_user_stripe_customer(db, uid)
        portal_options = {}
        info = _user_data.get("stripe") or {}
        if info.get("isProTrial") and not info.get("trialPaid"):
            configuration = os.getenv("ADGEN_PRO_TRIAL_PORTAL_CONFIGURATION_ID", "").strip()
            if configuration:
                portal_options["configuration"] = configuration
        session = stripe.billing_portal.Session.create(
            **portal_options,
            customer=customer_id,
            return_url=f"{FRONTEND_URL}/account?billing_return=1",
        )

        return {"url": session.url}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@stripe_router.post("/webhook")
async def stripe_webhook(request: Request):
    """
    Handles Stripe subscription and invoice events.

    Writes users/{uid}.stripe and creates idempotent billing notifications.
    Notification failures never block Stripe state synchronization.
    """
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    try:
        if WEBHOOK_SECRET:
            event = stripe.Webhook.construct_event(
                payload,
                sig_header,
                WEBHOOK_SECRET,
            )
        else:
            return JSONResponse(status_code=503, content={"error": "Stripe webhook signing secret is not configured"})
    except Exception as exc:
        return JSONResponse(
            status_code=400,
            content={"error": f"Webhook error: {exc}"},
        )

    db = get_db()
    event_id = str(event.get("id") or "")
    event_type = event.get("type")
    obj = event.get("data", {}).get("object", {}) or {}

    subscription_events = {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    }

    if event_type == "checkout.session.completed" and obj.get("mode") == "payment":
        try:
            grant = _grant_credit_pack_from_session(db, obj)
            _send_credit_confirmation_after_grant(db, obj, grant)
        except Exception as exc:
            print("CREDIT PACK FULFILLMENT ERROR:", repr(exc), flush=True)
            return JSONResponse(status_code=500, content={"error": "Credit fulfillment failed"})

    if event_type in subscription_events and not (
        event_type == "checkout.session.completed" and obj.get("mode") == "payment"
    ):
        customer_id = None
        sub_id = None
        status = None
        price_id = None
        tier = None
        period_start = None
        period_end = None
        sub_status = None

        customer_id = obj.get("customer")
        sub_id = obj.get("subscription") if event_type == "checkout.session.completed" else obj.get("id")
        if not sub_id:
            return {"received": True}
        subscription = stripe.Subscription.retrieve(sub_id, expand=["items.data.price"])
        sub_status = subscription.get("status")
        items = (subscription.get("items") or {}).get("data") or []
        price_id = (items[0].get("price") or {}).get("id") if items else None
        tier = price_id_to_tier(price_id)

        uid = _resolve_uid_for_customer(db, customer_id)

        if uid:
            user_ref = db.collection("users").document(uid)
            previous_user = user_ref.get().to_dict() or {}
            previous_stripe = previous_user.get("stripe") or {}
            previous_tier = previous_stripe.get("tier")
            previous_status = previous_stripe.get("status")

            projected = persist_subscription(db, uid, subscription)
            if projected.get("subscriptionId") != sub_id:
                return {"received": True}
            status = projected.get("status")
            tier = projected.get("tier")

            metadata = {
                "stripeEventId": event_id,
                "customerId": customer_id,
                "subscriptionId": sub_id,
                "tier": tier,
                "status": status,
            }

            if event_type == "customer.subscription.deleted":
                track_event(
                    db,
                    uid,
                    "subscription.canceled",
                    event_id=f"stripe:{event_id or sub_id}:canceled",
                    metadata={
                        **metadata,
                        "previousTier": previous_tier,
                    },
                )
                _create_billing_notification(
                    db,
                    uid,
                    event_key=f"subscription_canceled_{sub_id or event_id}",
                    title="Subscription canceled",
                    body=(
                        "Your subscription has been canceled. "
                        "You can choose a new plan anytime from My Account."
                    ),
                    notification_type="subscription_canceled",
                    metadata=metadata,
                )

            elif (
                event_type == "customer.subscription.updated"
                and tier
                and previous_tier
                and tier != previous_tier
            ):
                track_event(
                    db,
                    uid,
                    "subscription.plan_changed",
                    event_id=f"stripe:{event_id or sub_id}:plan_changed",
                    metadata={
                        **metadata,
                        "previousTier": previous_tier,
                    },
                )
                _create_billing_notification(
                    db,
                    uid,
                    event_key=f"plan_changed_{event_id or sub_id}",
                    title="Plan updated",
                    body=(
                        f"Your workspace is now on the "
                        f"{_tier_label(tier)} plan."
                    ),
                    notification_type="plan_changed",
                    metadata={
                        **metadata,
                        "previousTier": previous_tier,
                    },
                )

            elif (
                status == "active"
                and previous_status not in {"active", "trialing", "past_due"}
            ):
                track_event(
                    db,
                    uid,
                    "subscription.activated",
                    event_id=f"stripe:{event_id or sub_id}:activated",
                    metadata=metadata,
                )
                _create_billing_notification(
                    db,
                    uid,
                    event_key=f"subscription_activated_{sub_id or customer_id}",
                    title="Subscription activated",
                    body=(
                        f"Your {_tier_label(tier)} workspace is active. "
                        "You can start creating now."
                    ),
                    notification_type="subscription_activated",
                    link="/dashboard",
                    metadata=metadata,
                )

    elif event_type in {
        "subscription_schedule.created", "subscription_schedule.updated",
        "subscription_schedule.released", "subscription_schedule.completed",
        "subscription_schedule.canceled", "subscription_schedule.aborted",
    }:
        # Schedule edits can arrive without a subscription.updated event.
        # Re-read current Stripe state, never grant access from a future phase.
        customer_id = object_id(obj.get("customer"))
        uid = _resolve_uid_for_customer(db, customer_id) if customer_id else None
        if uid:
            subscription = _select_relevant_subscription(customer_id)
            if subscription:
                projected = persist_subscription(db, uid, subscription)
                if projected.get("billingScheduleKnown") is False:
                    return JSONResponse(status_code=503, content={"error": "Billing schedule not yet available"})

    elif event_type == "invoice.payment_failed":
        customer_id = obj.get("customer")
        uid = _resolve_uid_for_customer(db, customer_id)

        invoice_id = obj.get("id")
        subscription_id = _invoice_subscription_id(obj)
        amount_due = obj.get("amount_due")
        currency = str(obj.get("currency") or "usd").upper()

        if uid and subscription_id:
            subscription = stripe.Subscription.retrieve(subscription_id, expand=["items.data.price"])
            projected = persist_subscription(db, uid, subscription)
            if projected.get("subscriptionId") != subscription_id:
                return {"received": True}
            amount_text = ""
            try:
                amount_text = (
                    f" {currency} {int(amount_due or 0) / 100:,.2f}"
                )
            except Exception:
                amount_text = ""

            track_event(
                db,
                uid,
                "subscription.payment_failed",
                event_id=f"stripe:{event_id or invoice_id}:payment_failed",
                metadata={
                    "stripeEventId": event_id,
                    "invoiceId": invoice_id,
                    "customerId": customer_id,
                    "subscriptionId": subscription_id,
                    "amountDue": amount_due,
                    "currency": currency,
                },
            )

            _create_billing_notification(
                db,
                uid,
                event_key=f"payment_failed_{invoice_id or event_id}",
                title="Payment needs attention",
                body=(
                    f"We could not process your subscription payment"
                    f"{amount_text}. Update your billing method to avoid "
                    "interrupting workspace access."
                ),
                notification_type="payment_attention",
                metadata={
                    "stripeEventId": event_id,
                    "invoiceId": invoice_id,
                    "customerId": customer_id,
                    "subscriptionId": subscription_id,
                    "amountDue": amount_due,
                    "currency": currency,
                },
            )

    elif event_type == "invoice.paid":
        customer_id = obj.get("customer")
        uid = _resolve_uid_for_customer(db, customer_id)

        subscription_id = _invoice_subscription_id(obj)
        if uid and subscription_id:
            user_ref = db.collection("users").document(uid)
            current = user_ref.get().to_dict() or {}
            current_status = (current.get("stripe") or {}).get("status")
            subscription = stripe.Subscription.retrieve(subscription_id, expand=["items.data.price"])
            projected = persist_subscription(db, uid, subscription, invoice=obj)
            if projected.get("subscriptionId") != subscription_id:
                return {"received": True}
            if current_status == "past_due" and projected.get("status") == "active":

                track_event(
                    db,
                    uid,
                    "subscription.payment_recovered",
                    event_id=(
                        f"stripe:{event_id or obj.get('id')}:payment_recovered"
                    ),
                    metadata={
                        "stripeEventId": event_id,
                        "invoiceId": obj.get("id"),
                        "customerId": customer_id,
                    },
                )

                _create_billing_notification(
                    db,
                    uid,
                    event_key=f"payment_recovered_{obj.get('id') or event_id}",
                    title="Payment received",
                    body=(
                        "Your subscription payment was received and "
                        "your workspace remains active."
                    ),
                    notification_type="billing_resolved",
                    metadata={
                        "stripeEventId": event_id,
                        "invoiceId": obj.get("id"),
                        "customerId": customer_id,
                    },
                )

    return {"received": True}


@stripe_router.get("/sync-subscription")
def sync_subscription(
    session_id: Optional[str] = Query(default=None),
    authorization: Optional[str] = Header(default=None),
):
    """
    Synchronize the authenticated user's current Stripe subscription.

    - Checkout return: provide session_id.
    - Billing Portal return: omit session_id; the customer is derived securely
      from the authenticated user's Firestore record.
    """
    try:
        uid, _email, _claims = _require_authenticated_user(authorization)
        db = get_db()
        user_ref = db.collection("users").document(uid)
        user_data = user_ref.get().to_dict() or {}

        resolved_customer = None
        subscription = None
        resolved_session_status = None
        resolved_payment_status = None

        if session_id:
            session = stripe.checkout.Session.retrieve(
                session_id,
                expand=["subscription.items.data.price"],
            )

            session_uid = (
                session.get("client_reference_id")
                or (session.get("metadata") or {}).get("firebase_uid")
            )

            if session_uid != uid:
                raise HTTPException(
                    status_code=403,
                    detail="Checkout session does not belong to this account.",
                )

            resolved_customer = session.get("customer")
            subscription = session.get("subscription") or None
            resolved_session_status = session.get("status")
            resolved_payment_status = session.get("payment_status")

            if resolved_customer:
                resolved_uid = _resolve_uid_for_customer(
                    db,
                    resolved_customer,
                    expected_uid=uid,
                )
                if resolved_uid and resolved_uid != uid:
                    raise HTTPException(
                        status_code=403,
                        detail=(
                            "Checkout customer ownership could not be "
                            "verified for this account."
                        ),
                    )
        else:
            _stored_user, resolved_customer = _get_user_stripe_customer(db, uid)
            subscription = _select_relevant_subscription(resolved_customer)

        if not subscription and resolved_customer:
            subscription = _select_relevant_subscription(resolved_customer)

        if not subscription:
            raise HTTPException(
                status_code=404,
                detail="No Stripe subscription was found for this account.",
            )

        resolved_sub_id = subscription.get("id")
        resolved_sub_status = subscription.get("status") or "inactive"

        if not resolved_customer:
            resolved_customer = subscription.get("customer")

        items = (subscription.get("items") or {}).get("data") or []
        resolved_price_id = None

        if items and items[0].get("price"):
            resolved_price_id = items[0]["price"].get("id")

        resolved_tier = price_id_to_tier(resolved_price_id)

        if resolved_price_id and not resolved_tier:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "Stripe returned a price that ADGen cannot map to a plan. "
                        "Update STRIPE_PRICE_MAP_JSON on the backend."
                    ),
                    "code": "UNMAPPED_STRIPE_PRICE",
                    "priceId": resolved_price_id,
                },
            )

        resolved_period_start, resolved_period_end = (
            extract_subscription_period(subscription)
        )

        if resolved_customer:
            db.collection("stripe_customers").document(resolved_customer).set({"uid": uid}, merge=True)
        projected = persist_subscription(db, uid, subscription)
        status = projected.get("status")
        resolved_tier = projected.get("tier")

        return {
            "ok": True,
            "status": status,
            "subscription_status": resolved_sub_status,
            "session_status": resolved_session_status,
            "payment_status": resolved_payment_status,
            "price_id": resolved_price_id,
            "tier": resolved_tier,
            "current_period_start": resolved_period_start,
            "current_period_end": resolved_period_end,
            "scheduled_plan_change": projected.get("scheduledPlanChange"),
            "billing_schedule_known": projected.get("billingScheduleKnown"),
            "access_ends_at": projected.get("accessEndsAt"),
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))



@stripe_router.post("/analytics/claim-trial-milestones")
def claim_trial_milestones(authorization: Optional[str] = Header(default=None)):
    """Return one-time, backend-confirmed acquisition events to the user's browser.

    Uses the same first-paid marker as the existing Checkout purchase endpoint.
    No client-provided amount, event name, or subscription ID is accepted.
    """
    uid, _email, _claims = _require_authenticated_user(authorization)
    db = get_db()
    ref = db.collection("users").document(uid)
    allowed = {"trial_started", "trial_converted", "trial_canceled",
               "ad_account_connected", "first_campaign_analysis_completed", "purchase_completed"}
    events = []
    # Deterministic event IDs avoid a full event-history scan every time the UI refreshes.
    from customer_intelligence.trial_events import milestone_id
    claim_info = (_trial_claim_ref(db, uid).get().to_dict() or {})
    trial_sub = claim_info.get("subscriptionId")
    for name in allowed:
        scope = trial_sub if name.startswith("trial_") or name == "purchase_completed" else "first"
        if not scope:
            continue
        event_ref = db.collection("customer_intelligence_events").document(milestone_id(uid, name, scope))
        snap = event_ref.get()
        row = snap.to_dict() or {}
        if row.get("uid") != uid or row.get("eventName") != name or row.get("source") != "backend" or row.get("browserAnalyticsClaimed"):
            continue
        events.append((event_ref, row))
    events.sort(key=lambda item: (item[1].get("occurredAt") or 0, item[1].get("eventName") or ""))
    claimed = []
    for event_ref, row in events:
        name = row["eventName"]
        meta = row.get("metadata") or {}
        @gc_firestore.transactional
        def claim(tx):
            data = event_ref.get(transaction=tx).to_dict() or {}
            if data.get("browserAnalyticsClaimed"):
                return False
            if name == "purchase_completed":
                user = ref.get(transaction=tx).to_dict() or {}
                if (user.get("analytics") or {}).get("firstPaidPurchaseResolved"):
                    tx.set(event_ref, {"browserAnalyticsClaimed": True}, merge=True)
                    return False
                if not meta.get("invoiceId") or float(meta.get("value") or 0) <= 0:
                    return False
                tx.set(ref, {"analytics": {"firstPaidPurchaseResolved": True,
                    "firstPaidPurchaseTracked": True,
                    "firstPaidPurchaseResolvedAt": firestore.SERVER_TIMESTAMP,
                    "firstPaidPurchaseSubscriptionId": meta.get("subscriptionId"),
                    "firstPaidPurchaseTier": meta.get("tier") or "pro_monthly",
                    "firstPaidPurchaseValue": meta.get("value"),
                    "firstPaidPurchaseCurrency": meta.get("currency")}}, merge=True)
            tx.set(event_ref, {"browserAnalyticsClaimed": True,
                               "browserAnalyticsClaimedAt": firestore.SERVER_TIMESTAMP}, merge=True)
            return True
        if claim(db.transaction()):
            params = {"plan": meta.get("tier") or "pro_monthly"} if name.startswith("trial_") or name == "purchase_completed" else {}
            if meta.get("platform"):
                params["platform"] = meta["platform"]
            if name == "purchase_completed":
                params.update({"transaction_id": meta["invoiceId"], "value": float(meta["value"]),
                               "currency": meta.get("currency") or "USD",
                               "items": [{"item_id": params["plan"], "item_name": "ADGen " + _tier_label(params["plan"]),
                                          "price": float(meta["value"]), "quantity": 1}]})
            claimed.append({"name": name, "params": params})
    return {"events": claimed}
