# main.py
from urllib.parse import quote, urlparse
import os
import re
import json
import uuid
import asyncio
import requests
import time
from typing import List, Optional, Dict, Any

from dotenv import load_dotenv
from fastapi import (
    FastAPI,
    HTTPException,
    Header,
    Depends,
    UploadFile,
    File,
    Form,
    BackgroundTasks,
)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from openai import OpenAI
import base64

# Stripe router (separate file)
from stripe_server import stripe_router, price_id_to_tier, extract_subscription_period
import stripe

# Firebase auth + Firestore
from auth_helpers import get_db, get_bearer_token, verify_firebase_token
from usage_caps import (
    check_and_increment_usage,
    check_and_increment_resource,
    rollback_resource,
    peek_usage,
    peek_resource,
    get_tier_and_status,
    get_usage_period,
)

# admin dependency
from admin_guard import admin_required

# Amdin Page Imports
from fastapi import Header, HTTPException, Query
from typing import Any, Optional
from datetime import datetime, timezone

import firebase_admin
from firebase_admin import auth as admin_auth
from usage_caps import utc_month_key

import traceback
from fastapi.responses import JSONResponse, StreamingResponse
import io

from pydantic import BaseModel, Field
from google.cloud import firestore as gc_firestore
from usage_caps import peek_usage, get_tier_and_status

# feature gating + optimizer schemas
from entitlements import (
    require_optimizer,
    require_pro_or_business,
    build_entitlements_payload,
)
from plan_config import get_plan_config
from optimizer_schemas import OptimizeAdRequest, OptimizeAdResponse

# Runway
from video_jobs import router as video_router
from video_ads_v2 import router as video_v2_router
from storage_utils import (
    upload_bytes_to_firebase_storage,
    upload_bytes_to_firebase_storage_with_metadata,
    delete_firebase_storage_object,
)
from storage_tracking import (
    ensure_storage_available,
    get_storage_summary,
    register_storage_asset,
    release_storage_asset,
)
from brand_kits import router as brand_kits_router, resolve_brand_kit

from notification_utils import (
    create_notification,
    create_usage_notifications,
)

# Library Performace Schemas
from typing import Optional
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple
from fastapi import Query
from collections import Counter

# Google SMTP
import smtplib
from email.message import EmailMessage

# Campaign Manager
from campaign_backend.routes import router as campaign_router
from line_items.routes import router as line_items_router
from campaign_assets.routes import router as campaign_assets_router

#Google & Meta ADs Integration
from integrations.google_ads.routes import router as google_ads_router
from integrations.meta_ads.routes import router as meta_ads_router

#Performance Intelligence 
from performance_intelligence.routes import router as performance_intelligence_router
from performance_intelligence.service import generation_profile as get_intelligence_generation_profile

#Campaign Intelligence
from campaign_intelligence.routes import router as campaign_intelligence_router

#Reporting 
from reporting_engine import router as reporting_router

# Customer Intelligence
from customer_intelligence.routes import router as customer_intelligence_router
from customer_intelligence.event_service import track_event

#Email Engine
from email_engine.routes import router as email_engine_router

load_dotenv(override=True)

app = FastAPI()
app.include_router(campaign_router)
app.include_router(line_items_router)
app.include_router(campaign_assets_router)

app.include_router(video_router)
app.include_router(video_v2_router)
app.include_router(brand_kits_router)


app.include_router(google_ads_router)
app.include_router(meta_ads_router)
app.include_router(performance_intelligence_router)
app.include_router(campaign_intelligence_router)

app.include_router(reporting_router)
app.include_router(customer_intelligence_router)

app.include_router(email_engine_router)


class AdminRequestTierBody(BaseModel):
    requestedTier: str  # e.g. "starter_monthly", "pro_monthly", etc.


class AdminGrantCreditsBody(BaseModel):
    credits: int


class AdminClearTierRequestBody(BaseModel):
    confirm: bool = True


class CreativeStudioRewriteBody(BaseModel):
    text: str
    tone: str = "shorter"
    role: str = "text"
    brandKitId: Optional[str] = None


# -------------- visual prompt for image generation -----------------
def build_visual_prompt(
    *,
    product_name: str,
    subject: str,
    tone: str,
    goal: str,
    style_hint: str,
    extra_instructions: str = "",
) -> str:
    """
    Shared image prompt builder used by both /generate-ad and /generate-from-optimizer.

    Goals:
    - HARD anchor requested product_name (prevents category drift)
    - Great product photography composition
    - Aggressively prevent ANY text artifacts by banning text-carrying props + printed surfaces
    - Allow route-specific instructions via extra_instructions
    """

    product_name = (product_name or "").strip()
    subject = (subject or "").strip()
    extra = (extra_instructions or "").strip()

    base = (
        f"{style_hint}. "
        f"Ultra-realistic commercial product photography. "
        f"PRIMARY SUBJECT (must be depicted exactly): {product_name}. "
        f"Depict: {subject}. "
        f"The {product_name} must be the single primary hero object in the frame. "
        f"ONLY ONE product total: exactly 1 {product_name}. "
        f"No duplicates, no multiples, no sets, no bundles, no lineup, no collection. "
        f"Do not show more than one unit of the product. "
        f"If multiple items are shown, they must be identical variations of the same product model only. "
        f"Do NOT substitute with other product categories. "
        f"{(extra + ' ') if extra else ''}"
        # ✅ Composition that does NOT invite text
        f"Plain seamless studio backdrop, clean and minimal. "
        f"Single hero product shot, centered, with empty BLANK background space. "
        f"No lifestyle scene. No marketing set. No product showcase boards. No collages. "
        f"Professional commercial lighting, realistic proportions, natural shadows. "
        f"Create an ad-ready social media image in a {tone.lower()} tone. "
        f"Goal: {goal}. "
        # Background variety
        f"Background must be a solid seamless backdrop with a SINGLE smooth color (no gradients, no textures). "
        f"Vary the backdrop color across generations and choose a color that complements the product. "
        f"Pick ONE of these backdrop colors (rotate between them over multiple generations): "
        f"cool white, soft light gray, slate gray, charcoal, pale blue, muted navy, sage green, "
        f"forest green, blush pink, muted terracotta, lavender, sand-white."
        f"AVOID beige/tan unless explicitly requested. "
        # ✅ Hard “no text” + hard ban on props that usually contain text
        f"Brand-neutral and unbranded. "
        f"ABSOLUTELY NO TEXT OR WRITING ANYWHERE: "
        f"no words, no letters, no numbers, no symbols, no glyphs, no fake writing. "
        f"NO logos, NO brand marks, NO trademarks, NO icons. "
        f"NO packaging, NO boxes, NO labels, NO stickers, NO tags, NO instruction cards, "
        f"NO posters, NO signage, NO billboards, NO magazines, NO brochures, NO placards, "
        f"NO screens or UI, NO QR codes, NO barcodes, NO watermarks. "
        f"No printed graphics or printed textures anywhere in the scene. "
        f"Background must be smooth and blank: no embossing, no engraving, no debossing, "
        f"no letter-shaped or symbol-shaped geometry, no patterns that resemble writing. "
        f"NO textures or materials that resemble writing surfaces (e.g. paper, cardboard). "
        # ✅ General avoid list (keep shorter + focused)
        f"AVOID: distorted products, warped shapes, melted surfaces, extra random objects, "
        f"surreal elements, cartoon/illustration style, heavy CGI look, faces, hands, fingers."
    )

    return " ".join(base.split())


# ---------------- CORS ----------------
FRONTEND_URL = (os.getenv("FRONTEND_URL") or "").rstrip("/")
origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://adgenmcm.com",
    "https://www.adgenmcm.com",
]
if FRONTEND_URL:
    origins.append(FRONTEND_URL)

origins = list(dict.fromkeys(origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------- Basic health ----------------
@app.get("/")
def root():
    return {"status": "ok", "service": "AdGen backend"}


@app.get("/admin/health", dependencies=[Depends(admin_required)])
def admin_health():
    return {"ok": True, "admin": True}


# ---------------- OpenAI ----------------
OPENAI_API_KEY = (os.getenv("OPENAI_API_KEY") or "").strip()
OPENAI_TEXT_MODEL = (os.getenv("OPENAI_TEXT_MODEL") or "gpt-5.5").strip()
OPENAI_IMAGE_MODEL = (os.getenv("OPENAI_IMAGE_MODEL") or "gpt-image-2").strip()
print(f"[ADGen] OpenAI Image Model: {OPENAI_IMAGE_MODEL}", flush=True)

if not OPENAI_API_KEY:
    raise RuntimeError("OPENAI_API_KEY is missing.")

client = OpenAI(api_key=OPENAI_API_KEY)

def public_image_generation_error(exc: Exception) -> str:
    message = str(exc).lower()

    temporary_provider_errors = (
        "billing_hard_limit_reached",
        "billing_limit_user_error",
        "insufficient_quota",
        "rate_limit",
        "rate limit",
        "server_error",
        "service_unavailable",
        "timeout",
        "timed out",
    )

    if any(code in message for code in temporary_provider_errors):
        return (
            "Image generation is temporarily unavailable. "
            "Your image credit was not used. Please try again shortly."
        )

    return (
        "The image could not be generated. "
        "Your image credit was not used. Please try again."
    )


IMAGE_GENERATION_SIZES = {
    "1024x1024": "1024x1024",
    "1024x1792": "1024x1792",  # legacy callers
    "1792x1024": "1792x1024",  # legacy callers
    "1008x1792": "1008x1792",
    "1792x1008": "1792x1008",
    "1024x1280": "1024x1280",
    "1200x628": "1280x672",  # API dimensions must be multiples of 16
    "1536x512": "1536x512",
}


def generate_gpt_image_bytes(
    prompt: str,
    size: str = "1024x1024",
    input_image_url: str | None = None,
    input_image_urls: Optional[List[str]] = None,
) -> bytes:
    # Keep legacy requests compatible while generating exact new formats.
    requested_size = (size or "1024x1024").lower().replace(" ", "")
    safe_size = IMAGE_GENERATION_SIZES.get(requested_size, "1024x1024")
    model = OPENAI_IMAGE_MODEL
    prompt += (
        f"\nCompose specifically for the {size_to_aspect_ratio(requested_size).replace('x', ':')} "
        "canvas. Keep important product details, logos and ad text comfortably inside the edges."
    )

    image_urls = []

    if input_image_url:
        image_urls.append(input_image_url)

    if input_image_urls:
        image_urls.extend(
            [u for u in input_image_urls if isinstance(u, str) and u.startswith("http")]
        )

    image_urls = image_urls[:4]  # logo + max 3 references

    def download_image_tuple(url: str, idx: int):
        r = requests.get(url, timeout=30)
        r.raise_for_status()

        content_type = (
            (r.headers.get("content-type") or "image/png").split(";")[0].lower()
        )

        if content_type == "image/jpg":
            content_type = "image/jpeg"

        if content_type not in {"image/png", "image/jpeg", "image/webp"}:
            raise RuntimeError(f"Unsupported reference image type: {content_type}")

        ext = {
            "image/png": "png",
            "image/jpeg": "jpg",
            "image/webp": "webp",
        }[content_type]

        return (f"reference_{idx}.{ext}", r.content, content_type)

    if image_urls:
        image_files = [
            download_image_tuple(url, idx) for idx, url in enumerate(image_urls)
        ]

        result = client.images.edit(
            model=model,
            image=image_files if len(image_files) > 1 else image_files[0],
            prompt=prompt,
            size=safe_size,
            quality="medium",
        )
    else:
        result = client.images.generate(
            model=model,
            prompt=prompt,
            size=safe_size,
            quality="medium",
        )

    image_b64 = result.data[0].b64_json
    if not image_b64:
        raise RuntimeError("GPT Image returned no image data.")

    image_bytes = base64.b64decode(image_b64)
    if requested_size == "1200x628":
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_bytes)) as image:
            fitted = ImageOps.fit(image, (1200, 628), method=Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            fitted.save(buffer, format="PNG")
            return buffer.getvalue()
    return image_bytes


# ---------------- Models ----------------
class AdRequest(BaseModel):
    companyName: Optional[str] = None
    product_name: str
    description: str
    audience: str
    tone: str
    platform: str
    imageSize: str
    useBrandKit: bool = True
    brandKitId: Optional[str] = None
    brandProductName: Optional[str] = None
    useBrandTemplate: bool = False  # legacy boolean retained for older clients
    brandTemplateId: Optional[str] = None

    offer: Optional[str] = None

    # Optional exact creative copy controls
    # Normalized image creative limits: 50 headline / 150 body / 25 CTA.
    headline: Optional[str] = Field(default=None, max_length=50)
    primary_text: Optional[str] = Field(default=None, max_length=150)
    cta: Optional[str] = Field(default=None, max_length=25)

    # Optional standard ad elements. Defaults preserve the current behavior.
    includeHeadline: bool = True
    includeBody: bool = True
    includeCta: bool = True
    logoMode: str = "none"

    goal: Optional[str] = None
    stylePreset: Optional[str] = None
    productType: Optional[str] = None

    campaignObjective: Optional[str] = None
    referenceImageUrls: Optional[List[str]] = None
    referenceImageMode: Optional[str] = "product_reference"

    # Performance Intelligence applies the user's learned generation profile.
    usePerformanceIntelligence: bool = False

    # Legacy winners text (keep for backwards compatibility)
    winnerGuidance: Optional[str] = None

    # ✅ NEW structured winners (preferred over winnerGuidance)
    winnerProfile: Optional[Dict[str, Any]] = None
    winnersApply: Optional[List[str]] = None
    winnersInfluence: Optional[float] = 0.5


class ContactForm(BaseModel):
    name: str
    email: str
    message: str


class FirstGenerationClaimRequest(BaseModel):
    kind: str
    jobId: str


class UploadCreativesResponse(BaseModel):
    urls: List[str]


class GenerateFromOptimizerRequest(BaseModel):
    # Keep Optimizer-generated image copy on the same normalized limits
    # as the standard Image Generator.
    improved_headline: str = Field(max_length=50)
    improved_primary_text: str = Field(max_length=150)
    improved_cta: str = Field(max_length=25)
    improved_image_prompt: str = Field(max_length=3000)
    imageSize: str = "1024x1024"
    useBrandKit: bool = True
    brandKitId: Optional[str] = None
    creative_image_urls: Optional[List[str]] = None
    companyName: Optional[str] = None
    product_name: Optional[str] = None
    productName: Optional[str] = None
    description: Optional[str] = None
    productType: Optional[str] = None
    stylePreset: Optional[str] = None
    tone: Optional[str] = None
    goal: Optional[str] = None
    platform: Optional[str] = None

    # Preserve or intentionally change the structure used by the optimized image.
    includeHeadline: bool = True
    includeBody: bool = True
    includeCta: bool = True
    logoMode: str = "none"


class PerformanceUpdate(BaseModel):
    # Qualification-critical delivery and outcome volume.
    impressions: Optional[int] = None
    clicks: Optional[int] = None
    conversions: Optional[float] = None

    # Rates and costs may be entered manually or derived below.
    ctr: Optional[float] = None
    cpc: Optional[float] = None
    cpa: Optional[float] = None
    cpm: Optional[float] = None

    spend: Optional[float] = None  # $
    revenue: Optional[float] = None  # $  (used to compute ROAS)

    thumb_stop_rate: Optional[float] = None
    view_3s: Optional[float] = None
    view_6s: Optional[float] = None
    hold_rate: Optional[float] = None
    conversion_rate: Optional[float] = None

    marked_successful: Optional[bool] = None
    notes: Optional[str] = None


# ---------------- First-generation analytics ----------------
def _generation_sort_key(kind: str, job_id: str, data: Dict[str, Any]):
    try:
        created_at = int(data.get("createdAt") or 0)
    except Exception:
        created_at = 0

    # Stable ordering if two eligible jobs were created within the same second.
    kind_rank = 0 if kind == "image" else 1
    return (created_at, kind_rank, str(job_id))


def _earliest_successful_generation(db, uid: str):
    earliest = None

    for kind, collection, output_field in (
        ("image", "image_jobs", "imageUrl"),
        ("video", "video_jobs", "finalVideoUrl"),
    ):
        for snap in db.collection(collection).where("uid", "==", uid).stream():
            data = snap.to_dict() or {}
            if str(data.get("status") or "").lower() != "succeeded":
                continue
            if not data.get(output_field):
                continue

            candidate = {
                "kind": kind,
                "jobId": snap.id,
                "createdAt": data.get("createdAt"),
                "trackingEligible": bool(data.get("firstGenerationTrackingEligible")),
                "key": _generation_sort_key(kind, snap.id, data),
            }
            if earliest is None or candidate["key"] < earliest["key"]:
                earliest = candidate

    return earliest


@app.post("/analytics/claim-first-generation")
def claim_first_generation(
    payload: FirstGenerationClaimRequest,
    authorization: str | None = Header(default=None),
):
    """
    Resolve a user's lifetime first successful Image/Video generation exactly once.

    Jobs created before this tracking feature do not have
    `firstGenerationTrackingEligible`, so existing users are safely classified as
    historical and will never generate a false first-generation conversion later.
    """
    uid, _email, _claims = require_user(authorization)
    db = get_db()

    kind = str(payload.kind or "").strip().lower()
    job_id = str(payload.jobId or "").strip()

    if kind not in {"image", "video"}:
        raise HTTPException(status_code=400, detail="kind must be 'image' or 'video'.")
    if not job_id:
        raise HTTPException(status_code=400, detail="jobId is required.")

    collection = "image_jobs" if kind == "image" else "video_jobs"
    output_field = "imageUrl" if kind == "image" else "finalVideoUrl"
    job_ref = db.collection(collection).document(job_id)
    job_snap = job_ref.get()

    if not job_snap.exists:
        raise HTTPException(status_code=404, detail="Generation job not found.")

    job = job_snap.to_dict() or {}
    if job.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")
    if str(job.get("status") or "").lower() != "succeeded" or not job.get(output_field):
        raise HTTPException(status_code=409, detail="Generation is not successfully completed yet.")

    earliest = _earliest_successful_generation(db, uid)
    if earliest is None:
        raise HTTPException(status_code=409, detail="No successful generation was found.")

    current_is_earliest = (
        earliest.get("kind") == kind
        and earliest.get("jobId") == job_id
    )
    earliest_is_eligible = bool(earliest.get("trackingEligible"))

    user_ref = db.collection("users").document(uid)

    @gc_firestore.transactional
    def _resolve(transaction: gc_firestore.Transaction):
        user_snap = user_ref.get(transaction=transaction)
        user_data = user_snap.to_dict() or {}
        analytics = user_data.get("analytics") or {}

        if analytics.get("firstGenerationResolved"):
            return {
                "track": False,
                "reason": "already_resolved",
                "firstGenerationKind": analytics.get("firstGenerationKind"),
                "firstGenerationJobId": analytics.get("firstGenerationJobId"),
            }

        # Existing users already had a successful generation before this feature
        # existed. Resolve them as historical so no future generation can fire it.
        if not earliest_is_eligible:
            now = int(time.time())
            transaction.update(user_ref, {
                "analytics.firstGenerationResolved": True,
                "analytics.firstGenerationResolvedAt": now,
                "analytics.firstGenerationKind": earliest.get("kind"),
                "analytics.firstGenerationJobId": earliest.get("jobId"),
                "analytics.firstGenerationCreatedAt": earliest.get("createdAt"),
                "analytics.firstGenerationTracked": False,
                "analytics.firstGenerationHistorical": True,
            })
            return {
                "track": False,
                "reason": "historical_generation_exists",
                "firstGenerationKind": earliest.get("kind"),
                "firstGenerationJobId": earliest.get("jobId"),
            }

        # If another new eligible job is actually the earliest, leave the marker
        # unresolved. That job's success callback can still claim the event.
        if not current_is_earliest:
            return {
                "track": False,
                "reason": "waiting_for_earliest_generation",
                "firstGenerationKind": earliest.get("kind"),
                "firstGenerationJobId": earliest.get("jobId"),
            }

        now = int(time.time())
        transaction.update(user_ref, {
            "analytics.firstGenerationResolved": True,
            "analytics.firstGenerationResolvedAt": now,
            "analytics.firstGenerationKind": kind,
            "analytics.firstGenerationJobId": job_id,
            "analytics.firstGenerationCreatedAt": earliest.get("createdAt"),
            "analytics.firstGenerationTracked": True,
            "analytics.firstGenerationHistorical": False,
        })

        return {
            "track": True,
            "reason": "first_generation",
            "firstGenerationKind": kind,
            "firstGenerationJobId": job_id,
        }

    result = _resolve(db.transaction())

    if result.get("track"):
        try:
            track_event(
                db,
                uid,
                "generation.first_completed",
                event_id=f"first_generation:{kind}:{job_id}",
                metadata={"generationType": kind, "jobId": job_id},
            )
        except Exception as exc:
            print("FIRST GENERATION EVENT TRACK ERROR:", repr(exc), flush=True)

    return {"ok": True, **result}


# ---------------- Generation progress jobs ----------------
class ProgressStartResponse(BaseModel):
    jobId: str
    status: str = "queued"


IMAGE_PROGRESS = {
    "queued": (5, "Preparing your creative request."),
    "validated": (12, "Request validated."),
    "loading_brand_kit": (20, "Applying your Active Brand."),
    "building_prompts": (32, "Building creative strategy and prompts."),
    "generating_creative": (48, "Generating ad copy and image."),
    "uploading_creative": (82, "Uploading your creative."),
    "saving_library": (94, "Saving to your Library."),
    "succeeded": (100, "Creative complete."),
    "failed": (100, "Creative generation stopped."),
}

OPTIMIZER_PROGRESS = {
    "queued": (5, "Preparing campaign analysis."),
    "validated": (12, "Campaign details validated."),
    "loading_brand_kit": (20, "Applying your Active Brand."),
    "analyzing_creative": (34, "Analyzing uploaded creative."),
    "evaluating_performance": (52, "Evaluating performance and creative."),
    "building_recommendations": (78, "Building recommendations and improved copy."),
    "saving_results": (94, "Preparing optimization results."),
    "succeeded": (100, "Optimization complete."),
    "failed": (100, "Optimization stopped."),
}

OPTIMIZER_GENERATION_PROGRESS = {
    "queued": (5, "Preparing optimized creative."),
    "validated": (12, "Optimization results validated."),
    "loading_brand_kit": (22, "Applying your Active Brand."),
    "building_prompt": (34, "Building improved creative direction."),
    "generating_creative": (54, "Generating optimized image."),
    "uploading_creative": (84, "Uploading your creative."),
    "saving_library": (94, "Saving to your Library."),
    "succeeded": (100, "Optimized creative complete."),
    "failed": (100, "Creative generation stopped."),
}


def _progress_collection(kind: str) -> str:
    return "image_generation_jobs" if kind == "image" else "optimizer_jobs"


def set_generation_progress(
    db,
    kind: str,
    job_id: Optional[str],
    stage: str,
    *,
    message: Optional[str] = None,
    percent: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
):
    if not job_id:
        return
    table = (
        IMAGE_PROGRESS
        if kind == "image"
        else (
            OPTIMIZER_GENERATION_PROGRESS
            if kind == "optimizer_generation"
            else OPTIMIZER_PROGRESS
        )
    )
    default_percent, default_message = table.get(
        stage, (0, stage.replace("_", " ").title())
    )
    payload = {
        "progressStage": stage,
        "progressMessage": message or default_message,
        "progressPercent": int(default_percent if percent is None else percent),
        "updatedAt": int(time.time()),
    }
    if extra:
        payload.update(extra)
    db.collection(_progress_collection(kind)).document(job_id).set(payload, merge=True)


def rollback_reserved_usage_with_logging(
    *,
    db,
    uid: str,
    resource: str,
    reservation: Optional[Dict[str, Any]],
    amount: int,
    job_id: Optional[str],
    context: str,
) -> bool:
    """
    Attempt to refund a previously reserved usage unit and always log the result.

    This helper intentionally does not raise. The original generation error must
    remain the user-facing failure, while rollback problems are made visible in
    backend logs for investigation.
    """
    if not reservation:
        print(
            "USAGE ROLLBACK SKIPPED:",
            {
                "context": context,
                "uid": uid,
                "jobId": job_id,
                "resource": resource,
                "reason": "no reservation",
            },
            flush=True,
        )
        return False

    period_key = (
        reservation.get("periodKey")
        or reservation.get("month")
    )

    try:
        refunded = rollback_resource(
            db,
            uid,
            resource,
            period_key,
            amount,
            plan_amount=reservation.get("planCharged"),
            purchased_amount=int(reservation.get("purchasedCharged") or 0),
        )

        print(
            "USAGE ROLLBACK RESULT:",
            {
                "context": context,
                "uid": uid,
                "jobId": job_id,
                "resource": resource,
                "amount": amount,
                "periodKey": period_key,
                "refunded": bool(refunded),
                "reservationUsed": reservation.get("used"),
                "reservationCap": reservation.get("cap"),
            },
            flush=True,
        )

        if not refunded:
            print(
                "USAGE ROLLBACK WARNING:",
                {
                    "context": context,
                    "uid": uid,
                    "jobId": job_id,
                    "resource": resource,
                    "periodKey": period_key,
                    "message": (
                        "rollback_resource returned False; "
                        "the reserved usage may still be charged."
                    ),
                },
                flush=True,
            )

        return bool(refunded)

    except Exception as rollback_error:
        print(
            "USAGE ROLLBACK ERROR:",
            {
                "context": context,
                "uid": uid,
                "jobId": job_id,
                "resource": resource,
                "periodKey": period_key,
                "error": repr(rollback_error),
            },
            flush=True,
        )
        traceback.print_exc()
        return False


# ---------------- Image failure cost protection ----------------
IMAGE_FAILURE_COOLDOWN_SECONDS = int(os.getenv("IMAGE_FAILURE_COOLDOWN_SECONDS", "90"))
IMAGE_FAILURE_WINDOW_SECONDS = int(os.getenv("IMAGE_FAILURE_WINDOW_SECONDS", "1800"))
IMAGE_FAILURE_MAX_PER_WINDOW = int(os.getenv("IMAGE_FAILURE_MAX_PER_WINDOW", "3"))
IMAGE_GLOBAL_FAILURE_WINDOW_SECONDS = int(os.getenv("IMAGE_GLOBAL_FAILURE_WINDOW_SECONDS", "300"))
IMAGE_GLOBAL_FAILURE_THRESHOLD = int(os.getenv("IMAGE_GLOBAL_FAILURE_THRESHOLD", "5"))
IMAGE_GLOBAL_PAUSE_SECONDS = int(os.getenv("IMAGE_GLOBAL_PAUSE_SECONDS", "300"))

IMAGE_FAILURE_GUARD_COLLECTION = "generation_failure_guards"
IMAGE_FAILURE_CATEGORIES = ("provider", "storage", "copy", "unexpected")


def _safe_failure_timestamps(value: Any) -> List[int]:
    if not isinstance(value, list):
        return []
    timestamps: List[int] = []
    for item in value:
        try:
            timestamps.append(int(item))
        except (TypeError, ValueError):
            continue
    return timestamps


def _classify_image_failure(detail: Any) -> str:
    message = str(detail or "").lower()
    if any(marker in message for marker in (
        "firebase", "storage", "upload", "bucket", "blob", "file size", "storage limit",
    )):
        return "storage"
    if any(marker in message for marker in (
        "copy", "chat.completions", "ad copy", "prepare the ad copy", "text model",
    )):
        return "copy"
    if any(marker in message for marker in (
        "openai", "image generation", "rate limit", "rate_limit", "timeout", "timed out",
        "service unavailable", "service_unavailable", "server error", "server_error",
        "quota", "billing", "provider",
    )):
        return "provider"
    return "unexpected"


def _image_user_failure_ref(db, uid: str):
    return db.collection(IMAGE_FAILURE_GUARD_COLLECTION).document(f"image_user_{uid}")


def _image_global_failure_ref(db, category: str):
    safe_category = category if category in IMAGE_FAILURE_CATEGORIES else "unexpected"
    return db.collection(IMAGE_FAILURE_GUARD_COLLECTION).document(
        f"image_global_{safe_category}"
    )


def _record_image_generation_failure(
    *, db, uid: Optional[str], job_id: Optional[str], category: str, detail: Any,
) -> None:
    """Record a server-side image failure without ever masking the original error."""
    if not uid:
        print(
            "IMAGE FAILURE GUARD RECORD SKIPPED:",
            {"jobId": job_id, "category": category, "reason": "missing uid"},
            flush=True,
        )
        return

    now = int(time.time())
    safe_category = category if category in IMAGE_FAILURE_CATEGORIES else "unexpected"
    user_ref = _image_user_failure_ref(db, uid)
    global_ref = _image_global_failure_ref(db, safe_category)

    try:
        @gc_firestore.transactional
        def _tx(transaction: gc_firestore.Transaction):
            user_snap = user_ref.get(transaction=transaction)
            global_snap = global_ref.get(transaction=transaction)
            user_data = user_snap.to_dict() or {}
            global_data = global_snap.to_dict() or {}

            user_cutoff = now - IMAGE_FAILURE_WINDOW_SECONDS
            user_timestamps = [
                ts for ts in _safe_failure_timestamps(user_data.get("failureTimestamps"))
                if ts >= user_cutoff
            ]
            user_timestamps.append(now)

            user_blocked_until = now + IMAGE_FAILURE_COOLDOWN_SECONDS
            if len(user_timestamps) >= IMAGE_FAILURE_MAX_PER_WINDOW:
                oldest_counted = user_timestamps[-IMAGE_FAILURE_MAX_PER_WINDOW]
                user_blocked_until = max(
                    user_blocked_until,
                    oldest_counted + IMAGE_FAILURE_WINDOW_SECONDS,
                )

            global_cutoff = now - IMAGE_GLOBAL_FAILURE_WINDOW_SECONDS
            global_timestamps = [
                ts for ts in _safe_failure_timestamps(global_data.get("failureTimestamps"))
                if ts >= global_cutoff
            ]
            global_timestamps.append(now)

            existing_global_block = int(global_data.get("blockedUntil") or 0)
            global_blocked_until = existing_global_block
            if len(global_timestamps) >= IMAGE_GLOBAL_FAILURE_THRESHOLD:
                global_blocked_until = max(
                    existing_global_block,
                    now + IMAGE_GLOBAL_PAUSE_SECONDS,
                )

            transaction.set(
                user_ref,
                {
                    "scope": "user",
                    "resource": "images",
                    "uid": uid,
                    "failureTimestamps": user_timestamps,
                    "failureCountInWindow": len(user_timestamps),
                    "lastFailureAt": now,
                    "lastFailureCategory": safe_category,
                    "lastFailureJobId": job_id,
                    "lastFailureDetail": str(detail or "")[:1000],
                    "blockedUntil": user_blocked_until,
                    "updatedAt": gc_firestore.SERVER_TIMESTAMP,
                },
                merge=True,
            )
            transaction.set(
                global_ref,
                {
                    "scope": "global",
                    "resource": "images",
                    "category": safe_category,
                    "failureTimestamps": global_timestamps,
                    "failureCountInWindow": len(global_timestamps),
                    "lastFailureAt": now,
                    "lastFailureJobId": job_id,
                    "lastFailureDetail": str(detail or "")[:1000],
                    "blockedUntil": global_blocked_until,
                    "updatedAt": gc_firestore.SERVER_TIMESTAMP,
                },
                merge=True,
            )
            return {
                "userFailureCount": len(user_timestamps),
                "userBlockedUntil": user_blocked_until,
                "globalFailureCount": len(global_timestamps),
                "globalBlockedUntil": global_blocked_until,
            }

        result = _tx(db.transaction())
        print(
            "IMAGE FAILURE GUARD RECORDED:",
            {"uid": uid, "jobId": job_id, "category": safe_category, **result},
            flush=True,
        )
        if int(result.get("globalBlockedUntil") or 0) > now:
            print(
                "IMAGE GLOBAL CIRCUIT BREAKER OPENED:",
                {
                    "category": safe_category,
                    "blockedUntil": result.get("globalBlockedUntil"),
                    "failureCount": result.get("globalFailureCount"),
                },
                flush=True,
            )
    except Exception as guard_error:
        print(
            "IMAGE FAILURE GUARD RECORD ERROR:",
            {"uid": uid, "jobId": job_id, "category": safe_category, "error": repr(guard_error)},
            flush=True,
        )
        traceback.print_exc()


def _check_image_generation_failure_guard(*, db, uid: str) -> None:
    """Block costly retries before usage is reserved or an API call is made."""
    now = int(time.time())
    try:
        user_data = _image_user_failure_ref(db, uid).get().to_dict() or {}
        user_blocked_until = int(user_data.get("blockedUntil") or 0)
        if user_blocked_until > now:
            raise HTTPException(
                status_code=429,
                detail={
                    "message": (
                        "Image generation is temporarily paused after several unsuccessful "
                        "attempts. Please try again shortly."
                    ),
                    "code": "IMAGE_USER_FAILURE_COOLDOWN",
                    "retryAfterSeconds": max(1, user_blocked_until - now),
                    "blockedUntil": user_blocked_until,
                    "failureCount": int(user_data.get("failureCountInWindow") or 0),
                },
            )

        active_global_blocks = []
        for category in IMAGE_FAILURE_CATEGORIES:
            data = _image_global_failure_ref(db, category).get().to_dict() or {}
            blocked_until = int(data.get("blockedUntil") or 0)
            if blocked_until > now:
                active_global_blocks.append({
                    "category": category,
                    "blockedUntil": blocked_until,
                    "failureCount": int(data.get("failureCountInWindow") or 0),
                })

        if active_global_blocks:
            latest = max(active_global_blocks, key=lambda item: item["blockedUntil"])
            raise HTTPException(
                status_code=503,
                detail={
                    "message": (
                        "Image generation is temporarily paused while ADGen recovers from "
                        "repeated service failures. Please try again shortly. Your image "
                        "credit was not used."
                    ),
                    "code": "IMAGE_GLOBAL_CIRCUIT_OPEN",
                    "retryAfterSeconds": max(1, latest["blockedUntil"] - now),
                    "blockedUntil": latest["blockedUntil"],
                    "category": latest["category"],
                },
            )
    except HTTPException:
        raise
    except Exception as guard_error:
        print(
            "IMAGE FAILURE GUARD CHECK ERROR:",
            {"uid": uid, "error": repr(guard_error)},
            flush=True,
        )
        traceback.print_exc()


async def _run_image_generation_job(
    job_id: str, payload: AdRequest, authorization: str
):
    db = get_db()
    try:
        result = await generate_ad(payload, authorization, progress_job_id=job_id)
        set_generation_progress(
            db,
            "image",
            job_id,
            "succeeded",
            extra={"status": "succeeded", "result": result, "error": None},
        )
    except HTTPException as exc:
        print(
            "IMAGE BACKGROUND JOB FAILED:",
            {
                "jobId": job_id,
                "statusCode": exc.status_code,
                "detail": exc.detail,
            },
            flush=True,
        )

        job_data = (
            db.collection("image_generation_jobs")
            .document(job_id)
            .get()
            .to_dict()
            or {}
        )

        if int(exc.status_code or 0) >= 500:
            _record_image_generation_failure(
                db=db,
                uid=job_data.get("uid"),
                job_id=job_id,
                category=_classify_image_failure(exc.detail),
                detail=exc.detail,
            )

        error_message = (
            str(exc.detail)
            if isinstance(exc.detail, str)
            else "Creative generation failed."
        )

        set_generation_progress(
            db,
            "image",
            job_id,
            "failed",
            message=error_message,
            extra={"status": "failed", "error": exc.detail},
        )

        create_notification(
            db,
            uid=(
                db.collection("image_generation_jobs").document(job_id).get().to_dict()
                or {}
            ).get("uid"),
            event_key=f"image_failed_{job_id}",
            title="Image generation failed",
            body="Your creative could not be completed. Review the request and try again.",
            notification_type="generation_failed",
            link="/adgenerator",
            metadata={"jobId": job_id},
        )
    except Exception as exc:
        print(
            "IMAGE BACKGROUND JOB UNEXPECTED ERROR:",
            {
                "jobId": job_id,
                "error": repr(exc),
            },
            flush=True,
        )
        traceback.print_exc()

        job_data = (
            db.collection("image_generation_jobs")
            .document(job_id)
            .get()
            .to_dict()
            or {}
        )

        _record_image_generation_failure(
            db=db,
            uid=job_data.get("uid"),
            job_id=job_id,
            category=_classify_image_failure(exc),
            detail=repr(exc),
        )

        set_generation_progress(
            db,
            "image",
            job_id,
            "failed",
            message="Creative generation failed.",
            extra={"status": "failed", "error": str(exc)},
        )

        job_data = (
            db.collection("image_generation_jobs").document(job_id).get().to_dict()
            or {}
        )

        create_notification(
            db,
            uid=job_data.get("uid"),
            event_key=f"image_failed_{job_id}",
            title="Image generation failed",
            body="Your creative could not be completed. Review the request and try again.",
            notification_type="generation_failed",
            link="/adgenerator",
            metadata={"jobId": job_id},
        )


async def _run_optimizer_job(
    job_id: str,
    payload: OptimizeAdRequest,
    authorization: str,
):
    db = get_db()

    try:
        result = await optimize_ad(
            payload,
            authorization,
            progress_job_id=job_id,
        )

        result_data = (
            result.model_dump() if hasattr(result, "model_dump") else dict(result)
        )

        set_generation_progress(
            db,
            "optimizer",
            job_id,
            "succeeded",
            extra={
                "status": "succeeded",
                "result": result_data,
                "error": None,
            },
        )

    except HTTPException as exc:
        print(
            "OPTIMIZER BACKGROUND JOB FAILED:",
            {
                "jobId": job_id,
                "statusCode": exc.status_code,
                "detail": exc.detail,
            },
            flush=True,
        )

        set_generation_progress(
            db,
            "optimizer",
            job_id,
            "failed",
            message=(
                str(exc.detail)
                if isinstance(exc.detail, str)
                else "Optimization failed."
            ),
            extra={
                "status": "failed",
                "error": exc.detail,
            },
        )

        job_data = (
            db.collection("optimizer_jobs").document(job_id).get().to_dict() or {}
        )

        create_notification(
            db,
            uid=job_data.get("uid"),
            event_key=f"optimizer_failed_{job_id}",
            title="Optimization could not be completed",
            body=(
                "Your campaign analysis stopped before completion. "
                "Review the inputs and try again."
            ),
            notification_type="generation_failed",
            link="/optimizer",
            metadata={"jobId": job_id},
        )

    except Exception as exc:
        print(
            "OPTIMIZER BACKGROUND JOB UNEXPECTED ERROR:",
            {
                "jobId": job_id,
                "error": repr(exc),
            },
            flush=True,
        )
        traceback.print_exc()

        set_generation_progress(
            db,
            "optimizer",
            job_id,
            "failed",
            message="Optimization failed.",
            extra={
                "status": "failed",
                "error": str(exc),
            },
        )

        job_data = (
            db.collection("optimizer_jobs").document(job_id).get().to_dict() or {}
        )

        create_notification(
            db,
            uid=job_data.get("uid"),
            event_key=f"optimizer_failed_{job_id}",
            title="Optimization could not be completed",
            body=(
                "Your campaign analysis stopped before completion. "
                "Review the inputs and try again."
            ),
            notification_type="generation_failed",
            link="/optimizer",
            metadata={
                "jobId": job_id,
                "error": str(exc)[:300],
            },
        )


async def _run_optimizer_generation_job(
    job_id: str,
    payload: GenerateFromOptimizerRequest,
    authorization: str,
):
    db = get_db()

    try:
        result = await generate_from_optimizer(
            payload,
            authorization,
            progress_job_id=job_id,
        )

        set_generation_progress(
            db,
            "optimizer_generation",
            job_id,
            "succeeded",
            extra={
                "status": "succeeded",
                "result": result,
                "error": None,
            },
        )

    except HTTPException as exc:
        print(
            "OPTIMIZER IMAGE BACKGROUND JOB FAILED:",
            {
                "jobId": job_id,
                "statusCode": exc.status_code,
                "detail": exc.detail,
            },
            flush=True,
        )

        job_data = (
            db.collection("optimizer_jobs")
            .document(job_id)
            .get()
            .to_dict()
            or {}
        )

        if int(exc.status_code or 0) >= 500:
            _record_image_generation_failure(
                db=db,
                uid=job_data.get("uid"),
                job_id=job_id,
                category=_classify_image_failure(exc.detail),
                detail=exc.detail,
            )

        set_generation_progress(
            db,
            "optimizer_generation",
            job_id,
            "failed",
            message=(
                str(exc.detail)
                if isinstance(exc.detail, str)
                else "Creative generation failed."
            ),
            extra={
                "status": "failed",
                "error": exc.detail,
            },
        )

        job_data = (
            db.collection("optimizer_jobs").document(job_id).get().to_dict() or {}
        )

        create_notification(
            db,
            uid=job_data.get("uid"),
            event_key=f"optimizer_creative_failed_{job_id}",
            title="Optimized creative failed",
            body=(
                "The optimized image could not be completed. "
                "Your analysis results are still available."
            ),
            notification_type="generation_failed",
            link="/optimizer",
            metadata={"jobId": job_id},
        )

    except Exception as exc:
        print(
            "OPTIMIZER IMAGE BACKGROUND JOB UNEXPECTED ERROR:",
            {
                "jobId": job_id,
                "error": repr(exc),
            },
            flush=True,
        )
        traceback.print_exc()

        job_data = (
            db.collection("optimizer_jobs")
            .document(job_id)
            .get()
            .to_dict()
            or {}
        )

        _record_image_generation_failure(
            db=db,
            uid=job_data.get("uid"),
            job_id=job_id,
            category=_classify_image_failure(exc),
            detail=repr(exc),
        )

        set_generation_progress(
            db,
            "optimizer_generation",
            job_id,
            "failed",
            message="Creative generation failed.",
            extra={
                "status": "failed",
                "error": str(exc),
            },
        )

        job_data = (
            db.collection("optimizer_jobs").document(job_id).get().to_dict() or {}
        )

        create_notification(
            db,
            uid=job_data.get("uid"),
            event_key=f"optimizer_creative_failed_{job_id}",
            title="Optimized creative failed",
            body=(
                "The optimized image could not be completed. "
                "Your analysis results are still available."
            ),
            notification_type="generation_failed",
            link="/optimizer",
            metadata={
                "jobId": job_id,
                "error": str(exc)[:300],
            },
        )


def _read_progress_job(db, collection: str, job_id: str, uid: str, admin: bool):
    snap = db.collection(collection).document(job_id).get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Progress job not found.")
    data = snap.to_dict() or {}
    if not admin and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")
    return {"jobId": job_id, **data}

ACTIVE_IMAGE_GENERATION_STATUSES = {
    "queued",
    "running",
    "pending",
    "processing",
}

# Prevent interrupted Render deploys/process restarts from leaving a progress
# document that blocks the Image Generator or Optimizer image generation forever.
# This is intentionally conservative: normal image jobs should complete well
# before this threshold, while genuinely active jobs continue to block duplicates.
IMAGE_STALE_JOB_SECONDS = max(
    300,
    int(os.getenv("IMAGE_STALE_JOB_SECONDS", "900")),
)


def _recover_stale_image_progress_job(
    snap,
    *,
    now: int,
    stale_after_seconds: int,
    error_message: str,
) -> bool:
    """
    Mark an abandoned image progress job as failed when it has had no progress
    activity for the configured stale window.

    Returns True only when the job was recovered and should no longer block
    a new generation.
    """
    data = snap.to_dict() or {}
    status = str(data.get("status") or "").strip().lower()

    if status not in ACTIVE_IMAGE_GENERATION_STATUSES:
        return False

    created_at = int(data.get("createdAt") or 0)
    updated_at = int(data.get("updatedAt") or 0)
    last_activity_at = max(created_at, updated_at)

    if not last_activity_at:
        age_seconds = stale_after_seconds + 1
    else:
        age_seconds = max(0, now - last_activity_at)

    if age_seconds < stale_after_seconds:
        return False

    snap.reference.set(
        {
            "status": "failed",
            "error": error_message,
            "progressStage": "failed",
            "progressMessage": error_message,
            "progressPercent": 100,
            "staleRecovery": True,
            "staleRecoveredAt": now,
            "updatedAt": now,
        },
        merge=True,
    )

    print(
        "IMAGE STALE JOB RECOVERY:",
        {
            "jobId": snap.id,
            "status": status,
            "ageSeconds": age_seconds,
            "staleAfterSeconds": stale_after_seconds,
        },
        flush=True,
    )
    return True


def require_no_active_image_generation(db, uid: str) -> None:
    """
    Prevent one user from starting multiple image generations at the same time.

    Checks progress-job collections, not the completed Library collection.
    Stale interrupted progress records are marked failed so they cannot block
    the Image Generator or Optimizer image generation indefinitely.
    """
    now = int(time.time())

    # Regular Ad Generator image jobs
    for snap in (
        db.collection("image_generation_jobs")
        .where("uid", "==", uid)
        .limit(25)
        .stream()
    ):
        data = snap.to_dict() or {}
        status = str(data.get("status") or "").strip().lower()

        if status not in ACTIVE_IMAGE_GENERATION_STATUSES:
            continue

        recovered = _recover_stale_image_progress_job(
            snap,
            now=now,
            stale_after_seconds=IMAGE_STALE_JOB_SECONDS,
            error_message=(
                "The previous image generation was interrupted before it "
                "completed. Please try again."
            ),
        )
        if recovered:
            continue

        raise HTTPException(
            status_code=429,
            detail="You already have an image generation in progress.",
        )

    # Optimizer-generated image jobs
    for snap in (
        db.collection("optimizer_jobs")
        .where("uid", "==", uid)
        .limit(25)
        .stream()
    ):
        data = snap.to_dict() or {}

        job_type = str(data.get("jobType") or "").strip().lower()
        status = str(data.get("status") or "").strip().lower()

        if (
            job_type != "optimizer_generation"
            or status not in ACTIVE_IMAGE_GENERATION_STATUSES
        ):
            continue

        recovered = _recover_stale_image_progress_job(
            snap,
            now=now,
            stale_after_seconds=IMAGE_STALE_JOB_SECONDS,
            error_message=(
                "The previous optimized image generation was interrupted before "
                "it completed. Please try again."
            ),
        )
        if recovered:
            continue

        raise HTTPException(
            status_code=429,
            detail="You already have an image generation in progress.",
        )


# ---------------- Helpers ----------------
def upload_png_to_firebase_storage(img_bytes: bytes, uid: str) -> dict:
    """Upload a generated PNG and return durable storage metadata."""
    return upload_bytes_to_firebase_storage_with_metadata(
        img_bytes,
        uid,
        content_type="image/png",
        folder="generated_ads",
        filename_hint="creative.png",
    )


async def analyze_uploaded_creatives(urls: List[str]) -> str:
    """
    Best-effort creative analysis for uploaded creative images.
    Uses a vision-capable model if available; safe fallback otherwise.
    Output is injected as HIGH PRIORITY context.
    """
    urls = [u for u in (urls or []) if isinstance(u, str) and u.startswith("http")]
    if not urls:
        return ""

    urls = urls[:4]

    prompt = (
        "Analyze these ad creative images for performance.\n"
        "Return concise bullet points ONLY:\n"
        "- What the creative shows (product/scene)\n"
        "- Hook/message clarity\n"
        "- Visual hierarchy (what stands out first)\n"
        "- Likely friction points\n"
        "- 3 concrete improvement ideas\n"
        "Be decisive and practical."
    )

    try:
        vision_model = (os.getenv("OPENAI_VISION_MODEL") or "gpt-4o-mini").strip()

        messages = [
            {
                "role": "system",
                "content": "You are a direct-response creative strategist.",
            },
            {
                "role": "user",
                "content": (
                    [{"type": "text", "text": prompt}]
                    + [{"type": "image_url", "image_url": {"url": u}} for u in urls]
                ),
            },
        ]

        resp = await asyncio.to_thread(
            lambda: client.chat.completions.create(
                model=vision_model,
                messages=messages,
                max_tokens=450,
            )
        )
        out = (resp.choices[0].message.content or "").strip()
        return out[:2000]
    except Exception:
        return (
            "Uploaded creatives were provided. Prioritize what is actually shown in the creative: "
            "clarify the hook, strengthen the focal point, reduce clutter, align the visual story "
            "to the offer/goal, keep clean hierarchy, avoid text-heavy designs."
        )


def extract_locked_scene_text(text: str, limit: int = 12) -> List[str]:
    """
    Extract only user text that is explicitly marked as exact scene text.

    Examples matched:
    - says exactly: "Buy now"
    - says exactly: “Rough morning?”
    - reads exactly: "OPEN"
    - text exactly: “ENERGY RETURN: 94%”

    This intentionally does NOT treat ordinary quoted text as locked content.
    """
    source = str(text or "")
    if not source:
        return []

    matches = re.findall(
        r'(?i)\bexactly\s*:\s*[“"]([^”"\r\n]{1,240})[”"]',
        source,
    )

    locked: List[str] = []
    seen = set()

    for match in matches:
        value = str(match or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        locked.append(value)
        if len(locked) >= limit:
            break

    return locked


def build_locked_scene_text_section(items: List[str]) -> str:
    if not items:
        return ""

    rendered = "\n".join(
        f'{index}. "{value}"'
        for index, value in enumerate(items, start=1)
    )

    return f"""
==================================================
LOCKED SCENE TEXT — RENDER VERBATIM
==================================================

The user explicitly marked the following in-scene text as exact:

{rendered}

These strings are immutable visual content.

• Render each listed string exactly as written.
• Do not rewrite, shorten, improve, paraphrase, summarize, substitute,
  autocorrect, or creatively reinterpret any listed string.
• Preserve exact wording, spelling, punctuation, capitalization, and numbers.
• Render each string only where the user's scene instructions place it.
• Do not replace a listed string with stronger, cleaner, or more advertising-like copy.
• If a listed phrase sounds unusual, render it anyway exactly as supplied.
""".strip()


def _extract_json_object(text: str) -> dict:
    """Best-effort extraction of a JSON object from model output."""
    text = (text or "").strip()
    if not text:
        return {}

    try:
        return json.loads(text)
    except Exception:
        pass

    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return {}


def size_to_aspect_ratio(size: str) -> str:
    s = (size or "").lower().replace(" ", "")
    if s in ("1024x1792", "1008x1792", "720x1280", "1080x1920"):
        return "9x16"
    if s in ("1792x1024", "1792x1008", "1280x720", "1920x1080"):
        return "16x9"
    if s == "1024x1280":
        return "4x5"
    if s == "1200x628":
        return "1.91x1"
    if s == "1536x512":
        return "3x1"
    return "1x1"


def is_admin(claims: dict) -> bool:
    return claims.get("role") == "admin"


def require_user(authorization: str | None):
    token = get_bearer_token(authorization)
    if not token:
        raise HTTPException(
            status_code=401, detail="Missing Authorization Bearer token."
        )
    try:
        claims = verify_firebase_token(token)
        uid = claims.get("uid")
        email = claims.get("email")
        if not uid:
            raise HTTPException(status_code=401, detail="Invalid auth token (no uid).")
        return uid, email, claims
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired auth token.")


def require_pro_or_business_for_performance(db, uid: str, claims: dict):
    """
    Performance tracking is Pro & Business only.
    Admins bypass.
    """
    if is_admin(claims):
        return {"tier": "admin", "status": "active", "admin": True}

    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}
    tier, status = get_tier_and_status(user_doc)

    allowed_statuses = {"active", "trialing"}
    if status not in allowed_statuses and tier not in (None, "trial_monthly"):
        raise HTTPException(
            status_code=402,
            detail="Subscription inactive. Please subscribe to continue.",
        )

    # ✅ Pro & Business only
    require_pro_or_business(tier)

    return {"tier": tier, "status": status, "admin": False}


STYLE_HINTS = {
    "Minimal": "studio product hero shot, clean background, minimal props, crisp soft lighting",
    "Premium": "luxury editorial product hero shot, dramatic lighting, premium materials, high-end look",
    "Bold": "high contrast modern product photo, dynamic angle, punchy lighting, energetic composition",
    "Lifestyle": "lifestyle in-use scene in a realistic environment, natural daylight, candid composition",
    "UGC": "authentic user-generated style photo, handheld feel, casual environment, slight grain, imperfect framing",
}


# ✅ UPDATED: keyword-first + many more categories + productType normalized
import re


def infer_visual_subject(
    product_name: str, description: str, product_type: str | None = None
) -> str:
    """
    Generic subject builder:
    - NEVER swaps the user's product for something else
    - Uses description to extract helpful visual attributes (materials/colors/features)
    """
    pn = (product_name or "").strip()
    desc = (description or "").strip()

    # Basic attribute extraction (lightweight + safe)
    text = f"{pn}. {desc}".lower()

    # common materials/colors/finishes to help the model stay on target
    materials = []
    for m in [
        "leather",
        "faux leather",
        "mesh",
        "fabric",
        "wood",
        "metal",
        "plastic",
        "glass",
        "ceramic",
        "steel",
        "aluminum",
    ]:
        if m in text:
            materials.append(m)

    colors = []
    for c in [
        "black",
        "white",
        "gray",
        "grey",
        "beige",
        "tan",
        "brown",
        "silver",
        "gold",
        "blue",
        "green",
        "red",
    ]:
        if re.search(rf"\b{c}\b", text):
            colors.append(c)

    features = []
    for f in [
        "adjustable",
        "ergonomic",
        "wireless",
        "portable",
        "waterproof",
        "rechargeable",
        "lightweight",
        "compact",
        "premium",
        "minimal",
        "modern",
    ]:
        if f in text:
            features.append(f)

    # Build an attribute string that helps but doesn't override the object
    attr_bits = []
    if materials:
        attr_bits.append("materials: " + ", ".join(sorted(set(materials))))
    if colors:
        attr_bits.append("colors: " + ", ".join(sorted(set(colors))))
    if features:
        attr_bits.append("features: " + ", ".join(sorted(set(features))))

    attrs = ("; ".join(attr_bits)).strip()

    # ✅ Hard anchor: the subject is ALWAYS the user's product name
    if attrs:
        return f"{pn} ({attrs})"
    return pn

def _brand_kit_image_templates(brand_kit: dict | None) -> list[dict]:
    if not brand_kit:
        return []
    templates = brand_kit.get("imageTemplates")
    out = []
    if isinstance(templates, list):
        for index, item in enumerate(templates):
            if not isinstance(item, dict):
                continue
            url = str(item.get("referenceImageUrl") or "").strip()
            if not url:
                continue
            out.append({
                **item,
                "id": str(item.get("id") or f"template-{index + 1}"),
                "name": str(item.get("name") or f"Template {index + 1}").strip(),
                "referenceImageUrl": url,
                "consistency": (
                    "follow_closely"
                    if str(item.get("consistency") or "").strip().lower() == "follow_closely"
                    else "inspiration"
                ),
                "creativeDirection": str(item.get("creativeDirection") or "").strip(),
                "isDefault": bool(item.get("isDefault")),
            })
    if out:
        return out

    legacy_url = str(brand_kit.get("templateReferenceUrl") or "").strip()
    if legacy_url:
        return [{
            "id": "legacy-template",
            "name": "Brand Template",
            "referenceImageUrl": legacy_url,
            "consistency": (
                "follow_closely"
                if str(brand_kit.get("templateConsistency") or "").strip().lower() == "follow_closely"
                else "inspiration"
            ),
            "creativeDirection": "",
            "isDefault": True,
        }]
    return []


def _selected_brand_image_template(
    brand_kit: dict | None,
    template_id: str | None,
    *,
    legacy_enabled: bool = False,
) -> dict | None:
    templates = _brand_kit_image_templates(brand_kit)
    if not templates:
        return None
    requested = str(template_id or "").strip()
    if requested:
        for item in templates:
            if str(item.get("id") or "") == requested:
                return item
        return None
    if legacy_enabled:
        return next((item for item in templates if item.get("isDefault")), templates[0])
    return None


def _brand_kit_generation_references(
    brand_kit: dict | None,
    product_name: str,
    existing_urls: list[str] | None = None,
    *,
    brand_product_name: str | None = None,
    brand_template_id: str | None = None,
    use_brand_template: bool = False,
) -> list[str]:
    """Add selected Brand Kit references without displacing explicit user references."""
    existing = [
        u
        for u in (existing_urls or [])
        if isinstance(u, str) and u.startswith("http")
    ][:3]
    if not brand_kit:
        return existing

    extras = []
    target_value = brand_product_name or product_name or ""
    target = re.sub(r"[^a-z0-9]+", " ", target_value.lower()).strip()

    for product in brand_kit.get("products") or []:
        if not isinstance(product, dict):
            continue
        name = re.sub(
            r"[^a-z0-9]+",
            " ",
            str(product.get("name") or "").lower(),
        ).strip()
        url = product.get("referenceImageUrl")
        if url and name and target and (
            name == target or name in target or target in name
        ):
            extras.append(url)
            break

    selected_template = _selected_brand_image_template(
        brand_kit,
        brand_template_id,
        legacy_enabled=use_brand_template,
    )
    if selected_template and selected_template.get("referenceImageUrl"):
        extras.append(selected_template["referenceImageUrl"])

    # Explicit request references have priority. Logo is passed separately, so
    # keep this list to three additional images to stay inside the current four-image cap.
    for url in extras:
        if url not in existing and len(existing) < 3:
            existing.append(url)
    return existing


BRAND_KIT_TIERS = {
    "trial_monthly",
    "starter_monthly",
    "pro_monthly",
    "business_monthly",
    "early_access",
}


def build_brand_kit_prompt_context(brand_kit: dict | None) -> str:
    if not brand_kit:
        return ""

    colors = brand_kit.get("colors") or {}
    fonts = brand_kit.get("fonts") or {}

    active_lines = []
    disabled_lines = []

    def add(label, value):
        value = value.strip() if isinstance(value, str) else value
        if value:
            active_lines.append(f"✓ {label}: {value}")
        else:
            disabled_lines.append(f"• {label}")

    # Identity
    add("Brand name", brand_kit.get("brandName"))
    add("Website", brand_kit.get("websiteUrl"))
    add("Industry", brand_kit.get("industry"))
    add("Brand personality", brand_kit.get("brandPersonality"))
    add("Target audience", brand_kit.get("targetAudience"))
    add("Brand DNA", brand_kit.get("brandDna"))

    # Visual identity
    add("Logo", brand_kit.get("logoUrl"))
    add("Primary color", colors.get("primary"))
    add("Secondary color", colors.get("secondary"))
    add("Accent color", colors.get("accent"))
    add("Headline font", fonts.get("headline"))
    add("Body font", fonts.get("body"))
    add("CTA font", fonts.get("cta"))

    # Defaults / strategy
    add("Brand voice", brand_kit.get("voice"))
    add("Preferred CTA", brand_kit.get("preferredCta"))
    add("Preferred platform", brand_kit.get("preferredPlatform"))
    add("Preferred image style", brand_kit.get("imageStyle"))
    add("Preferred aspect ratio", brand_kit.get("aspectRatioPreference"))
    add("Offer style", brand_kit.get("offerStyle"))

    # Rules
    add("Extra instructions", brand_kit.get("notes"))
    add("Do list", brand_kit.get("doList"))
    add("Don't list", brand_kit.get("dontList"))
    add("Brand keywords", brand_kit.get("brandKeywords"))
    add("Negative keywords", brand_kit.get("negativeKeywords"))
    add("Compliance rules", brand_kit.get("complianceRules"))
    add("Products/services notes", brand_kit.get("productsServices"))

    # Brand Kit V2: persistent creative system and structured offerings.
    add("Brand creative direction", brand_kit.get("creativeDirection"))
    add("Required words & phrases", brand_kit.get("requiredPhrases"))
    add("Preferred ad layout", brand_kit.get("preferredAdLayout"))
    add("Logo placement", brand_kit.get("logoPlacement"))
    add("Headline placement", brand_kit.get("headlinePlacement"))
    add("CTA placement", brand_kit.get("ctaPlacement"))
    image_templates = _brand_kit_image_templates(brand_kit)
    if image_templates:
        add("Saved image templates", ", ".join(str(item.get("name") or "Template") for item in image_templates[:10]))

    products = brand_kit.get("products") or []
    if isinstance(products, list):
        for idx, product in enumerate(products[:10], start=1):
            if not isinstance(product, dict) or not product.get("name"):
                continue
            bits = [f"name={product.get('name')}"]
            if product.get("type"): bits.append(f"type={product.get('type')}")
            if product.get("description"): bits.append(f"description={product.get('description')}")
            if product.get("sellingPoints"): bits.append(f"selling points={product.get('sellingPoints')}")
            if product.get("isPrimary"): bits.append("primary=yes")
            if product.get("referenceImageUrl"): bits.append("reference image available=yes")
            add(f"Saved offering {idx}", "; ".join(bits))

    if not active_lines:
        return ""

    disabled_preview = "\n".join(disabled_lines[:12]) if disabled_lines else "None"

    return f"""
==================================================
ESTABLISHED BRAND IDENTITY
==================================================

Active Brand Kit Fields:
{chr(10).join(active_lines)}

Disabled / Blank Brand Kit Fields:
{disabled_preview}

Brand Kit Usage Rules:

• Treat active Brand Kit fields as the established brand identity.
• Only apply fields listed under Active Brand Kit Fields.
• Completely ignore disabled or blank fields.
• Do not invent missing colors, fonts, logo details, or brand rules.
• Use supplied colors for accents, CTA buttons, badges, highlights, backgrounds, and supporting design elements when appropriate.
• Use supplied fonts or close visual matches for headline, body, and CTA typography.
• Preserve brand voice, personality, audience, compliance rules, and creative restrictions when provided.
""".strip()


def ensure_stripe_period_for_user(db, uid: str, user_doc: dict) -> dict:
    stripe_obj = (user_doc or {}).get("stripe") or {}

    if stripe_obj.get("currentPeriodStart") and stripe_obj.get("currentPeriodEnd"):
        return user_doc

    customer_id = stripe_obj.get("customerId")
    if not customer_id:
        return user_doc

    try:
        subs = stripe.Subscription.list(
            customer=customer_id,
            status="all",
            limit=1,
            expand=["data.items"],
        )

        if not subs.data:
            return user_doc

        latest = subs.data[0]

        sub_id = latest.get("id")
        sub_status = latest.get("status")
        status = (
            "active" if sub_status in {"active", "trialing", "past_due"} else "pending"
        )

        price_id = None
        tier = None

        items = (latest.get("items") or {}).get("data") or []
        if items and items[0].get("price"):
            price_id = items[0]["price"].get("id")
            tier = price_id_to_tier(price_id)

        period_start, period_end = extract_subscription_period(latest)

        stripe_update = {
            "customerId": customer_id,
            "subscriptionId": sub_id,
            "status": status,
            "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }

        if price_id:
            stripe_update["priceId"] = price_id

        if tier:
            stripe_update["tier"] = tier

        if period_start:
            stripe_update["currentPeriodStart"] = int(period_start)

        if period_end:
            stripe_update["currentPeriodEnd"] = int(period_end)

        user_ref = db.collection("users").document(uid)
        user_ref.set({"stripe": stripe_update}, merge=True)

        refreshed = user_ref.get()
        return refreshed.to_dict() or user_doc

    except Exception as e:
        print("STRIPE PERIOD SELF-HEAL ERROR:", repr(e))
        return user_doc


# ---------------- Library Performance ----------------
def _safe_num(x):
    try:
        if x is None:
            return None
        n = float(x)
        if n != n:  # NaN
            return None
        return n
    except Exception:
        return None


def _pick(doc: dict, keys: List[str], default=None):
    for k in keys:
        v = doc.get(k)
        if v is not None and v != "":
            return v
    return default


def _get_perf(doc: dict) -> dict:
    p = doc.get("performance") or {}
    return p if isinstance(p, dict) else {}


def _has_perf(doc: dict) -> bool:
    p = _get_perf(doc)
    # consider it “has perf” if any of the key metrics exist
    for k in ("ctr", "cpc", "cpa", "cpm", "spend", "revenue", "roas"):
        if p.get(k) is not None:
            return True
    return False


def _creative_snapshot(kind: str, doc_id: str, doc: dict) -> dict:
    p = _get_perf(doc)

    # For display fields, try multiple likely locations safely
    product_name = _pick(doc, ["productName", "product_name"], default=None)
    title = (
        f"{kind.capitalize()} Ad"
        if not product_name
        else f"{kind.capitalize()}: {product_name}"
    )

    # URLs
    if kind == "video":
        url = _pick(doc, ["finalVideoUrl", "videoUrl"], default=None)
        thumb = _pick(doc, ["thumbnailUrl"], default=None)
        ratio = _pick(doc, ["ratio", "aspectRatio"], default=None)
    else:
        url = _pick(doc, ["imageUrl"], default=None)
        thumb = url
        ratio = _pick(doc, ["aspectRatio", "ratio"], default=None)

    created_at = doc.get("createdAt")
    status = doc.get("status")

    return {
        "id": doc_id,
        "kind": kind,
        "title": title,
        "createdAt": created_at,
        "status": status,
        "url": url,
        "thumbnailUrl": thumb,
        "ratio": ratio,
        "performance": {
            "ctr": _safe_num(p.get("ctr")),
            "cpc": _safe_num(p.get("cpc")),
            "cpa": _safe_num(p.get("cpa")),
            "cpm": _safe_num(p.get("cpm")),
            "spend": _safe_num(p.get("spend")),
            "revenue": _safe_num(p.get("revenue")),
            "roas": _safe_num(p.get("roas")),
            "marked_successful": (
                p.get("marked_successful")
                if isinstance(p.get("marked_successful"), bool)
                else None
            ),
        },
        # helpful context for “best averages”
        "meta": {
            "platform": _pick(doc, ["platform", "platformStyle"], default=None),
            "tone": _pick(doc, ["tone"], default=None),
            "stylePreset": _pick(doc, ["stylePreset", "style"], default=None),
            "model": _pick(doc, ["model"], default=None),
        },
    }


def _avg(nums: List[float]) -> Optional[float]:
    vals = [x for x in nums if isinstance(x, (int, float))]
    return round(sum(vals) / len(vals), 4) if vals else None


def _weighted_roas(items: List[dict]) -> Optional[float]:
    # weighted by spend when available: sum(revenue)/sum(spend)
    total_spend = 0.0
    total_revenue = 0.0
    for it in items:
        p = it.get("performance") or {}
        s = _safe_num(p.get("spend"))
        r = _safe_num(p.get("revenue"))
        if s is None or r is None or s <= 0:
            continue
        total_spend += s
        total_revenue += r
    if total_spend <= 0:
        return None
    return round(total_revenue / total_spend, 4)


def _rank(items: List[dict], key: str, desc: bool = True) -> List[dict]:
    def k(it):
        v = _safe_num((it.get("performance") or {}).get(key))
        return v if v is not None else (-1e18 if desc else 1e18)

    return sorted(items, key=k, reverse=desc)


def _rank_low(items: List[dict], key: str) -> List[dict]:
    # lowest first
    def k(it):
        v = _safe_num((it.get("performance") or {}).get(key))
        return v if v is not None else 1e18

    return sorted(items, key=k)


def _group_best(items: List[dict], group_key: str, min_spend: float) -> Dict[str, Any]:
    groups = defaultdict(list)
    for it in items:
        meta = it.get("meta") or {}
        g = meta.get(group_key)
        if not g:
            continue
        p = it.get("performance") or {}
        spend = _safe_num(p.get("spend")) or 0.0
        if spend < min_spend:
            continue
        groups[g].append(it)

    # compute summary per group
    out = []
    for g, arr in groups.items():
        roas = _weighted_roas(arr)
        ctrs = [_safe_num((x.get("performance") or {}).get("ctr")) for x in arr]
        cpas = [_safe_num((x.get("performance") or {}).get("cpa")) for x in arr]
        spends = [_safe_num((x.get("performance") or {}).get("spend")) for x in arr]
        cpms = [_safe_num((x.get("performance") or {}).get("cpm")) for x in arr]

        out.append(
            {
                "value": g,
                "count": len(arr),
                "avg_ctr": _avg([x for x in ctrs if x is not None]),
                "avg_cpa": _avg([x for x in cpas if x is not None]),
                "avg_cpm": _avg([x for x in cpms if x is not None]),
                "total_spend": round(sum([x for x in spends if x is not None]), 4),
                "weighted_roas": roas,
            }
        )

    # sort by weighted_roas desc, fallback to avg_ctr
    out.sort(
        key=lambda r: (
            r["weighted_roas"] if r["weighted_roas"] is not None else -1e18,
            r["avg_ctr"] if r["avg_ctr"] is not None else -1e18,
        ),
        reverse=True,
    )
    return {
        "best": out[0] if out else None,
        "rows": out[:10],
    }



def _profile_values(
    profile: Optional[Dict[str, Any]],
    key: str,
    limit: int = 3,
) -> List[str]:
    items = (profile or {}).get(key) or []
    values: List[str] = []

    if not isinstance(items, list):
        return values

    for item in items[:limit]:
        if isinstance(item, dict):
            value = item.get("value")
        else:
            value = item

        cleaned = str(value or "").strip()
        if cleaned:
            values.append(cleaned)

    return values


def inject_performance_intelligence_image(
    base_text: str,
    intelligence_response: Optional[Dict[str, Any]],
    *,
    include_headline: bool = True,
    include_cta: bool = True,
) -> str:
    """
    Adds concise, performance-learned creative direction.

    The current request and Brand Kit remain higher priority. The profile is
    applied only when qualified evidence exists and the learned field is
    compatible with the requested creative.
    """
    if not intelligence_response:
        return base_text

    profile = intelligence_response.get("profile") or {}
    qualified_count = int(
        intelligence_response.get("qualifiedCount") or 0
    )
    positive_count = int(
        intelligence_response.get("positiveCount") or 0
    )
    confidence = float(
        intelligence_response.get("confidence") or 0
    )

    if qualified_count <= 0 or positive_count <= 0 or not profile:
        return base_text

    constraints: List[str] = []

    colors = _profile_values(profile, "top_colors", 3)
    styles = _profile_values(profile, "top_visual_styles", 2)
    compositions = _profile_values(profile, "top_compositions", 2)
    backgrounds = _profile_values(profile, "top_backgrounds", 2)
    imagery_types = _profile_values(profile, "top_imagery_types", 2)
    tones = _profile_values(profile, "top_emotional_tones", 2)
    cta_openers = _profile_values(profile, "top_cta_openers", 2)
    headline_openers = _profile_values(
        profile,
        "top_headline_openers",
        2,
    )

    if colors:
        constraints.append(
            "Favor this learned color direction when compatible: "
            + ", ".join(colors)
            + "."
        )
    if styles:
        constraints.append(
            "Favor these learned visual styles: "
            + ", ".join(styles)
            + "."
        )
    if compositions:
        constraints.append(
            "Favor these learned compositions: "
            + ", ".join(compositions)
            + "."
        )
    if backgrounds:
        constraints.append(
            "Favor these learned background treatments: "
            + ", ".join(backgrounds)
            + "."
        )
    if imagery_types:
        constraints.append(
            "Favor these learned imagery types: "
            + ", ".join(imagery_types)
            + "."
        )
    if tones:
        constraints.append(
            "Favor these learned emotional tones: "
            + ", ".join(tones)
            + "."
        )
    if cta_openers and include_cta:
        constraints.append(
            "When generating a CTA, favor an opener such as: "
            + ", ".join(cta_openers)
            + "."
        )
    if headline_openers and include_headline:
        constraints.append(
            "When generating a headline, consider an opener such as: "
            + ", ".join(headline_openers)
            + "."
        )

    headline_length = profile.get(
        "average_winning_headline_length"
    )
    if headline_length is not None and include_headline:
        try:
            target = max(1, min(50, round(float(headline_length))))
            constraints.append(
                f"Aim for a headline near {target} characters."
            )
        except (TypeError, ValueError):
            pass

    product_prominence = profile.get(
        "average_winning_product_prominence_percent"
    )
    if product_prominence is not None:
        try:
            prominence = max(
                0,
                min(100, round(float(product_prominence))),
            )
            constraints.append(
                "Target approximately "
                f"{prominence}% product prominence in the composition."
            )
        except (TypeError, ValueError):
            pass

    if not constraints:
        return base_text

    confidence_percent = round(confidence * 100)
    section = (
        "\n==================================================\n"
        "PERFORMANCE INTELLIGENCE\n"
        "==================================================\n"
        f"Signal confidence: {confidence_percent}% from "
        f"{qualified_count} qualified results.\n"
        "Use these learned patterns as optimization guidance only. "
        "The user's current request and Brand Kit take priority. "
        "Do not copy a previous creative.\n"
        + "\n".join(f"• {item}" for item in constraints)
    )

    return f"{base_text}{section}"


def inject_winners_structured_image(
    base_text: str,
    winner_profile: Optional[Dict[str, Any]],
    winners_apply: Optional[List[str]],
    winners_influence: Optional[float],
) -> str:
    """
    Compact, structured winners constraints for image gen (NOT a blob).
    Safe + optional. Returns base_text unchanged if no profile or nothing applicable.
    """
    if not winner_profile:
        return base_text

    apply_set = set()
    for x in winners_apply or []:
        if isinstance(x, str) and x.strip():
            apply_set.add(x.strip().lower())

    # optional weight for future
    w = "default"
    try:
        if winners_influence is not None:
            w = str(round(float(winners_influence), 2))
    except Exception:
        w = "default"

    constraints = []

    top_tone = winner_profile.get("top_tone")
    top_platform = winner_profile.get("top_platform")
    top_ratio = winner_profile.get("top_ratio")
    top_style = winner_profile.get("top_stylePreset") or winner_profile.get("top_style")

    if top_tone and ("tone" in apply_set):
        constraints.append(f"Tone: {top_tone}.")
    if top_platform and ("platform" in apply_set):
        constraints.append(f"Optimize for platform: {top_platform}.")
    if top_ratio and ("ratio" in apply_set):
        constraints.append(f"Compose for aspect ratio: {top_ratio}.")
    if top_style and ("style" in apply_set):
        constraints.append(f"Style direction: {top_style}.")

    # optional do/avoid arrays (if you add them later to profile)
    do_list = winner_profile.get("do")
    avoid_list = winner_profile.get("avoid")
    if isinstance(do_list, list) and ("do" in apply_set):
        do_items = [str(v).strip() for v in do_list if str(v).strip()][:5]
        if do_items:
            constraints.append("Do: " + "; ".join(do_items) + ".")
    if isinstance(avoid_list, list) and ("avoid" in apply_set):
        avoid_items = [str(v).strip() for v in avoid_list if str(v).strip()][:5]
        if avoid_items:
            constraints.append("Avoid: " + "; ".join(avoid_items) + ".")

    if not constraints:
        return base_text

    return f"{base_text}\nWinners-based constraints (weight {w}): " + " ".join(
        constraints
    )


# ---------------- Usage ----------------
@app.get("/usage")
def get_usage(authorization: str | None = Header(default=None)):
    uid, _email, _claims = require_user(authorization)
    db = get_db()

    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}

    user_doc = ensure_stripe_period_for_user(db, uid, user_doc)

    tier, _status = get_tier_and_status(user_doc)

    return peek_usage(db, uid, tier, user_doc)


@app.get("/sync-my-subscription")
def sync_my_subscription(authorization: str | None = Header(default=None)):
    uid, _email, _claims = require_user(authorization)
    db = get_db()

    user_ref = db.collection("users").document(uid)
    user_doc = user_ref.get().to_dict() or {}
    stripe_obj = user_doc.get("stripe") or {}
    customer_id = stripe_obj.get("customerId")

    if not customer_id:
        raise HTTPException(
            status_code=400, detail="No Stripe customerId found for this user."
        )

    subs = stripe.Subscription.list(
        customer=customer_id,
        status="all",
        limit=1,
        expand=["data.items"],
    )

    if not subs.data:
        raise HTTPException(
            status_code=404, detail="No Stripe subscription found for this customer."
        )

    latest = subs.data[0]

    sub_id = latest.get("id")
    sub_status = latest.get("status")
    status = "active" if sub_status in {"active", "trialing", "past_due"} else "pending"

    price_id = None
    tier = None

    items = (latest.get("items") or {}).get("data") or []
    if items and items[0].get("price"):
        price_id = items[0]["price"].get("id")
        tier = price_id_to_tier(price_id)

    period_start, period_end = extract_subscription_period(latest)

    update_payload = {
        "stripe.customerId": customer_id,
        "stripe.subscriptionId": sub_id,
        "stripe.status": status,
        "stripe.updatedAt": gc_firestore.SERVER_TIMESTAMP,
    }

    if price_id:
        update_payload["stripe.priceId"] = price_id

    if tier:
        update_payload["stripe.tier"] = tier

    if period_start:
        update_payload["stripe.currentPeriodStart"] = int(period_start)

    if period_end:
        update_payload["stripe.currentPeriodEnd"] = int(period_end)

    user_ref.set(update_payload, merge=True)

    saved = user_ref.get().to_dict() or {}

    return {
        "ok": True,
        "uid": uid,
        "customer_id": customer_id,
        "status": status,
        "subscription_status": sub_status,
        "price_id": price_id,
        "tier": tier,
        "current_period_start": period_start,
        "current_period_end": period_end,
        "saved_stripe": saved.get("stripe"),
    }


@app.get("/me")
def me(authorization: str | None = Header(default=None)):
    uid, email, claims = require_user(authorization)
    db = get_db()

    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}
    tier, status = get_tier_and_status(user_doc)

    return {
        "uid": uid,
        "email": email,
        "tier": tier,
        "status": status,
        "isAdmin": is_admin(claims),
    }


@app.get("/me/entitlements")
def me_entitlements(authorization: str | None = Header(default=None)):
    uid, email, claims = require_user(authorization)
    db = get_db()

    user_ref = db.collection("users").document(uid)
    user_doc = user_ref.get().to_dict() or {}
    user_doc = ensure_stripe_period_for_user(db, uid, user_doc)
    tier, status = get_tier_and_status(user_doc)

    payload = build_entitlements_payload(tier)
    payload.update(
        {
            "uid": uid,
            "email": email,
            "status": status,
            "isAdmin": is_admin(claims),
            "usage": {
                "images": peek_resource(db, uid, tier, "images", user_doc),
                "videoCredits": peek_resource(db, uid, tier, "video_credits", user_doc),
                "optimizerRuns": peek_resource(
                    db, uid, tier, "optimizer_runs", user_doc
                ),
                "storage": get_storage_summary(db, uid, tier),
            },
            "period": get_usage_period(user_doc),
        }
    )
    return payload


@app.get("/storage/usage")
def storage_usage(authorization: str | None = Header(default=None)):
    uid, _email, _claims = require_user(authorization)
    db = get_db()
    user_doc = db.collection("users").document(uid).get().to_dict() or {}
    tier, _status = get_tier_and_status(user_doc)
    return get_storage_summary(db, uid, tier)


# ---------------- Contact ----------------
@app.post("/contact")
def send_contact_email(payload: ContactForm):
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    from_email = os.getenv("SMTP_FROM_EMAIL", smtp_user)
    from_name = os.getenv("SMTP_FROM_NAME", "AdGen MCM Support")
    to_email = os.getenv("SMTP_CONTACT_TO_EMAIL", from_email)

    if not all([smtp_host, smtp_user, smtp_password]):
        raise HTTPException(status_code=500, detail="SMTP configuration is incomplete.")

    subject = f"New Contact Form Message from {payload.name}"

    body = f"""
New contact form submission

----------------------------------------

Name:
{payload.name}

Email:
{payload.email}

----------------------------------------

Message:

{payload.message}
"""

    try:
        msg = EmailMessage()

        msg["Subject"] = subject
        msg["From"] = f"{from_name} <{from_email}>"
        msg["To"] = to_email
        msg["Reply-To"] = payload.email

        msg.set_content(body)

        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.send_message(msg)

        return {"success": True}

    except Exception as e:
        print("SMTP CONTACT ERROR:", repr(e))
        raise HTTPException(status_code=500, detail=f"Failed to send email: {str(e)}")


# ---------------- Upload creatives ----------------
@app.post("/upload-creatives", response_model=UploadCreativesResponse)
async def upload_creatives(
    files: List[UploadFile] = File(...),
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)

    # Starter/Pro/Business Optimizer upload access (admin bypass)
    if not admin:
        db = get_db()
        user_snap = db.collection("users").document(uid).get()
        user_doc = user_snap.to_dict() or {}
        tier, status = get_tier_and_status(user_doc)

        allowed_statuses = {"active", "trialing"}
        if status not in allowed_statuses and tier not in (None, "trial_monthly"):
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )
        require_optimizer(tier)

    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")
    if len(files) > 6:
        raise HTTPException(status_code=400, detail="Too many files. Max 6 images.")

    allowed_types = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
    urls: List[str] = []

    for f in files[:6]:
        ct = (f.content_type or "").lower().strip()
        if ct not in allowed_types:
            raise HTTPException(
                status_code=400, detail=f"Unsupported file type: {ct or 'unknown'}"
            )

        data = await f.read()
        if not data:
            continue
        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail="File too large. Max 8MB per image."
            )

        db = get_db()
        user_doc = db.collection("users").document(uid).get().to_dict() or {}
        tier, _status = get_tier_and_status(user_doc)
        if not admin:
            ensure_storage_available(db, uid, tier, len(data))
        stored = upload_bytes_to_firebase_storage_with_metadata(
            data,
            uid,
            content_type=ct,
            folder="uploaded_creatives",
            filename_hint=f.filename or None,
        )
        register_storage_asset(
            db, uid, size_bytes=stored["fileSizeBytes"], asset_type="image"
        )
        urls.append(stored["url"])

    if not urls:
        raise HTTPException(status_code=400, detail="No valid files uploaded.")

    return {"urls": urls}



@app.post("/creative-studio/upload-image")
async def upload_creative_studio_image(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
):
    """Persist a user-supplied Creative Studio source image as a Library asset."""
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    user_doc = db.collection("users").document(uid).get().to_dict() or {}
    tier, _status = get_tier_and_status(user_doc)

    # Creative Studio access is controlled by the app's existing feature gating.
    # This endpoint only requires authentication and enforces the user's storage limit.

    allowed_types = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
    content_type = (file.content_type or "").lower().strip()
    if content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Use PNG, JPG, JPEG, or WEBP.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded image is empty.")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail="Image too large. Maximum file size is 8MB."
        )

    if not admin:
        ensure_storage_available(db, uid, tier, len(data))

    stored = None
    registered = False
    try:
        stored = upload_bytes_to_firebase_storage_with_metadata(
            data,
            uid,
            content_type=content_type,
            folder="creative_studio_uploads",
            filename_hint=file.filename or "creative-studio-upload",
        )

        register_storage_asset(
            db,
            uid,
            size_bytes=stored["fileSizeBytes"],
            asset_type="image",
        )
        registered = True

        job_id = uuid.uuid4().hex
        filename = (file.filename or "Uploaded creative").strip()
        product_name = re.sub(r"\.[^.]+$", "", filename).strip() or "Uploaded creative"

        item = {
            "uid": uid,
            "createdAt": int(time.time()),
            "status": "succeeded",
            "source": "creative_studio_upload",
            "sourceType": "user_upload",
            "productName": product_name[:120],
            "originalFilename": filename[:255],
            "imageUrl": stored["url"],
            "storagePath": stored.get("storagePath"),
            "fileSizeBytes": stored.get("fileSizeBytes"),
            "contentType": stored.get("contentType"),
            "storageState": "active",
            "copy": {"headline": "", "primary_text": "", "cta": ""},
            "error": None,
        }
        db.collection("image_jobs").document(job_id).set(item)

        return {
            "ok": True,
            "item": {"id": job_id, **item},
            "storage": get_storage_summary(db, uid, tier),
        }
    except HTTPException:
        raise
    except Exception as exc:
        if stored and stored.get("storagePath"):
            try:
                delete_firebase_storage_object(stored["storagePath"])
            except Exception:
                pass
        if registered and stored:
            try:
                release_storage_asset(
                    db,
                    uid,
                    size_bytes=int(stored.get("fileSizeBytes") or 0),
                    asset_type="image",
                )
            except Exception:
                pass
        print("CREATIVE STUDIO UPLOAD ERROR:", repr(exc))
        raise HTTPException(
            status_code=500,
            detail="The image could not be added to Creative Studio. Please try again.",
        )


@app.get("/creative-studio/image/{job_id}")
async def get_creative_studio_image(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    """Stream a user's Library image through the API so canvas rendering is not blocked by CORS."""
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    snap = db.collection("image_jobs").document(job_id).get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Image not found.")

    item = snap.to_dict() or {}
    if not admin and item.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    image_url = item.get("imageUrl")
    if not image_url:
        raise HTTPException(
            status_code=404, detail="This Library item has no image URL."
        )

    try:
        response = requests.get(image_url, timeout=30)
        response.raise_for_status()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not retrieve image: {exc}")

    content_type = (
        response.headers.get("content-type") or item.get("contentType") or "image/png"
    )
    return StreamingResponse(io.BytesIO(response.content), media_type=content_type)


@app.get("/creative-studio/proxy-image")
async def proxy_creative_studio_image(
    url: str = Query(...),
    authorization: str | None = Header(default=None),
):
    """Proxy trusted Firebase/Google Storage images used as Studio logo and image layers."""
    require_user(authorization)
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed_hosts = {
        "firebasestorage.googleapis.com",
        "storage.googleapis.com",
    }
    if parsed.scheme not in {"https", "http"} or host not in allowed_hosts:
        raise HTTPException(
            status_code=400, detail="Only trusted storage image URLs can be loaded."
        )

    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not retrieve image: {exc}")

    content_type = response.headers.get("content-type") or "image/png"
    if not content_type.startswith("image/"):
        raise HTTPException(
            status_code=400, detail="The requested URL is not an image."
        )
    return StreamingResponse(io.BytesIO(response.content), media_type=content_type)


@app.post("/creative-studio/rewrite")
async def rewrite_creative_studio_text(
    payload: CreativeStudioRewriteBody,
    authorization: str | None = Header(default=None),
):
    """Rewrite only the selected editable Studio layer. Existing generator prompts are untouched."""
    uid, _email, _claims = require_user(authorization)
    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(
            status_code=400, detail="Select a text layer with copy before rewriting."
        )
    if len(text) > 800:
        raise HTTPException(
            status_code=400, detail="Selected text is too long to rewrite."
        )

    tone_map = {
        "shorter": "Make it shorter and clearer while preserving the exact meaning.",
        "premium": "Make it feel more premium, polished, and credible.",
        "urgent": "Add tasteful urgency without fake scarcity or unsupported claims.",
        "luxury": "Use refined luxury-brand language that remains concise.",
        "gen_z": "Use current, natural Gen Z language without forced slang.",
        "professional": "Make it professional, direct, and trustworthy.",
    }
    instruction = tone_map.get(payload.tone, tone_map["shorter"])

    brand_context = ""
    if payload.brandKitId:
        try:
            db = get_db()
            user_doc = db.collection("users").document(uid).get().to_dict() or {}
            kit = resolve_brand_kit(db, uid, payload.brandKitId, user_doc) or {}
            brand_context = "\nBrand voice/context: " + json.dumps(
                {
                    "brandName": kit.get("brandName") or kit.get("name"),
                    "voice": kit.get("voice"),
                    "brandPersonality": kit.get("brandPersonality"),
                    "doList": kit.get("doList"),
                    "dontList": kit.get("dontList"),
                    "complianceRules": kit.get("complianceRules"),
                },
                ensure_ascii=False,
            )
        except Exception:
            brand_context = ""

    system_prompt = (
        "You rewrite one editable advertising design layer. Return only the revised text, with no quotes, labels, or commentary. "
        "Do not invent prices, guarantees, statistics, testimonials, or product claims. Preserve the user's core meaning and factual details."
    )
    user_prompt = f"Layer role: {payload.role}\nInstruction: {instruction}{brand_context}\nOriginal text:\n{text}"

    try:
        response = await asyncio.to_thread(
            lambda: client.chat.completions.create(
                model=OPENAI_TEXT_MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.6,
                max_tokens=220,
            )
        )
        rewritten = (response.choices[0].message.content or "").strip().strip('"')
        if not rewritten:
            raise ValueError("Empty rewrite")
        return {"text": rewritten[:800]}
    except Exception as exc:
        print("CREATIVE STUDIO REWRITE ERROR:", repr(exc))
        raise HTTPException(
            status_code=502,
            detail="The selected copy could not be rewritten. Please try again.",
        )


@app.post("/creative-studio/save")
async def save_creative_studio_image(
    file: UploadFile = File(...),
    project: str = Form(...),
    title: str = Form("Creative Studio design"),
    source_image_job_id: str = Form(""),
    project_id: str = Form(""),
    save_as: bool = Form(False),
    authorization: str | None = Header(default=None),
):
    """
    Create or update a Creative Studio project.

    - New project:
      project_id is blank, or save_as=True.
    - Existing project update:
      project_id is provided and save_as=False.
    """
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    user_doc = db.collection("users").document(uid).get().to_dict() or {}
    tier, _status = get_tier_and_status(user_doc)

    content_type = (file.content_type or "image/png").lower().strip()

    if content_type not in {
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
    }:
        raise HTTPException(
            status_code=400,
            detail="Creative Studio can save PNG, JPG, or WEBP images.",
        )

    rendered_data = await file.read()

    if not rendered_data:
        raise HTTPException(
            status_code=400,
            detail="The rendered image is empty.",
        )

    if len(rendered_data) > 15 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail="The rendered image is too large.",
        )

    try:
        project_data = json.loads(project)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="The editable Studio project is invalid.",
        )

    if (
        not isinstance(project_data, dict)
        or not isinstance(project_data.get("layers", []), list)
    ):
        raise HTTPException(
            status_code=400,
            detail="The editable Studio project is invalid.",
        )

    if len(project_data.get("layers", [])) > 150:
        raise HTTPException(
            status_code=400,
            detail="This project contains too many layers.",
        )

    clean_title = (
        title
        or project_data.get("title")
        or project_data.get("metadata", {}).get("title")
        or "Creative Studio design"
    ).strip()[:120]

    requested_project_id = (project_id or "").strip()
    is_update = bool(requested_project_id) and not save_as

    existing_ref = None
    existing_item = None

    if is_update:
        existing_ref = db.collection("image_jobs").document(requested_project_id)
        existing_snapshot = existing_ref.get()

        if not existing_snapshot.exists:
            raise HTTPException(
                status_code=404,
                detail="Creative Studio project not found.",
            )

        existing_item = existing_snapshot.to_dict() or {}

        if not admin and existing_item.get("uid") != uid:
            raise HTTPException(
                status_code=403,
                detail="You do not have permission to update this project.",
            )

        if (
            existing_item.get("source") != "creative_studio"
            and existing_item.get("sourceType") != "creative_studio"
        ):
            raise HTTPException(
                status_code=400,
                detail="This Library item is not an editable Creative Studio project.",
            )

    if not admin:
        ensure_storage_available(
            db,
            uid,
            tier,
            len(rendered_data),
        )

    new_storage = None
    new_storage_registered = False
    firestore_saved = False

    try:
        new_storage = upload_bytes_to_firebase_storage_with_metadata(
            rendered_data,
            uid,
            content_type=content_type,
            folder="creative_studio_exports",
            filename_hint=file.filename or "creative-studio-export",
        )

        new_size_bytes = int(
            new_storage.get("fileSizeBytes") or len(rendered_data)
        )

        register_storage_asset(
            db,
            uid,
            size_bytes=new_size_bytes,
            asset_type="image",
        )
        new_storage_registered = True

        now = int(time.time())

        if is_update:
            job_id = requested_project_id
            document_ref = existing_ref
            created_at = int(existing_item.get("createdAt") or now)
        else:
            job_id = uuid.uuid4().hex
            document_ref = db.collection("image_jobs").document(job_id)
            created_at = now

        metadata = project_data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}

        project_data["title"] = clean_title
        project_data["projectId"] = job_id
        project_data["createdAt"] = int(
            project_data.get("createdAt") or created_at
        )
        project_data["updatedAt"] = now
        project_data["metadata"] = {
            **metadata,
            "title": clean_title,
            "projectId": job_id,
            "updatedAt": now,
        }

        item = {
            "uid": uid,
            "createdAt": created_at,
            "updatedAt": now,
            "status": "succeeded",
            "source": "creative_studio",
            "sourceType": "creative_studio",
            "sourceImageJobId": (
                source_image_job_id
                or (
                    existing_item.get("sourceImageJobId")
                    if existing_item
                    else None
                )
                or None
            ),
            "productName": clean_title,
            "title": clean_title,
            "imageUrl": new_storage["url"],
            "thumbnailUrl": new_storage["url"],
            "storagePath": new_storage.get("storagePath"),
            "fileSizeBytes": new_size_bytes,
            "contentType": (
                new_storage.get("contentType") or content_type
            ),
            "storageState": "active",
            "creativeProject": project_data,
            "copy": {
                "headline": "",
                "primary_text": "",
                "cta": "",
            },
            "error": None,
        }

        document_ref.set(item, merge=is_update)
        firestore_saved = True

        track_event(
            db,
            uid,
            "creative_studio.project_saved",
            event_id=f"creative_studio:{job_id}:{now}:saved",
            metadata={
                "projectId": job_id,
                "created": not is_update,
                "updated": is_update,
                "sourceImageJobId": item.get("sourceImageJobId"),
            },
        )

        if is_update and existing_item:
            old_storage_path = existing_item.get("storagePath")
            old_size_bytes = int(existing_item.get("fileSizeBytes") or 0)

            if (
                old_storage_path
                and old_storage_path != new_storage.get("storagePath")
            ):
                try:
                    delete_firebase_storage_object(old_storage_path)
                except Exception as cleanup_error:
                    print(
                        "CREATIVE STUDIO OLD FILE DELETE ERROR:",
                        repr(cleanup_error),
                    )

                try:
                    release_storage_asset(
                        db,
                        existing_item.get("uid") or uid,
                        size_bytes=old_size_bytes,
                        asset_type="image",
                    )
                except Exception as cleanup_error:
                    print(
                        "CREATIVE STUDIO OLD STORAGE RELEASE ERROR:",
                        repr(cleanup_error),
                    )

        return {
            "ok": True,
            "created": not is_update,
            "updated": is_update,
            "projectId": job_id,
            "item": {
                "id": job_id,
                **item,
            },
            "storage": get_storage_summary(db, uid, tier),
        }

    except HTTPException:
        raise

    except Exception as exc:
        if not firestore_saved and new_storage:
            new_storage_path = new_storage.get("storagePath")

            if new_storage_path:
                try:
                    delete_firebase_storage_object(new_storage_path)
                except Exception:
                    pass

            if new_storage_registered:
                try:
                    release_storage_asset(
                        db,
                        uid,
                        size_bytes=int(
                            new_storage.get("fileSizeBytes") or 0
                        ),
                        asset_type="image",
                    )
                except Exception:
                    pass

        print("CREATIVE STUDIO SAVE ERROR:", repr(exc))

        raise HTTPException(
            status_code=500,
            detail=(
                "The Creative Studio project could not be saved. "
                "Please try again."
            ),
        )


@app.post("/video/upload-image", response_model=UploadCreativesResponse)
async def upload_video_image(
    files: List[UploadFile] = File(...),
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)

    db = get_db()

    user_doc = db.collection("users").document(uid).get().to_dict() or {}

    tier, status = get_tier_and_status(user_doc)

    # Free, Trial, Starter, Pro, and Business may upload images for Video Ads.
    # Admin bypasses plan checks.
    if not admin:
        allowed_statuses = {"active", "trialing"}

        if status not in allowed_statuses:
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )

        allowed_video_tiers = {
            "free",
            "trial_monthly",
            "starter_monthly",
            "pro_monthly",
            "business_monthly",
        }

        if tier not in allowed_video_tiers:
            raise HTTPException(
                status_code=403,
                detail="Video generation is not available on your plan.",
            )

    if not files:
        raise HTTPException(
            status_code=400,
            detail="No files uploaded.",
        )

    if len(files) > 1:
        raise HTTPException(
            status_code=400,
            detail="Upload one image for image-to-video.",
        )

    allowed_types = {
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
    }

    uploaded_file = files[0]

    content_type = (uploaded_file.content_type or "").lower().strip()

    if content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=("Unsupported file type. " "Use PNG, JPG, JPEG, or WEBP."),
        )

    data = await uploaded_file.read()

    if not data:
        raise HTTPException(
            status_code=400,
            detail="The uploaded image is empty.",
        )

    max_file_size = 8 * 1024 * 1024

    if len(data) > max_file_size:
        raise HTTPException(
            status_code=413,
            detail="Image too large. Maximum file size is 8MB.",
        )

    # Match the storage_tracking function signatures already used
    # elsewhere in your current main.py.
    if not admin:
        ensure_storage_available(
            db,
            uid,
            tier,
            len(data),
        )

    try:
        stored = upload_bytes_to_firebase_storage_with_metadata(
            data,
            uid,
            content_type=content_type,
            folder="video_source_images",
            filename_hint=(uploaded_file.filename or "video-source-image"),
        )

        register_storage_asset(
            db,
            uid,
            size_bytes=stored["fileSizeBytes"],
            asset_type="image",
        )

    except HTTPException:
        raise

    except Exception as exc:
        print(
            "VIDEO SOURCE IMAGE UPLOAD ERROR:",
            repr(exc),
        )

        raise HTTPException(
            status_code=500,
            detail="The image could not be uploaded. Please try again.",
        )

    image_url = stored.get("url")

    if not image_url:
        raise HTTPException(
            status_code=500,
            detail="Image upload completed, but no image URL was returned.",
        )

    return {
        "urls": [image_url],
    }


@app.post("/upload-brand-logo")
async def upload_brand_logo(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
):
    uid, _email, _claims = require_user(authorization)

    allowed_types = {
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
        "image/svg+xml",
    }

    ct = (file.content_type or "").lower().strip()

    if ct not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail="Unsupported logo type. Use PNG, JPG, WEBP, or SVG.",
        )

    data = await file.read()

    if not data:
        raise HTTPException(status_code=400, detail="No file uploaded.")

    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Logo too large. Max 5MB.")

    db = get_db()
    user_doc = db.collection("users").document(uid).get().to_dict() or {}
    tier, _status = get_tier_and_status(user_doc)
    ensure_storage_available(db, uid, tier, len(data))
    stored = upload_bytes_to_firebase_storage_with_metadata(
        data,
        uid,
        content_type=ct,
        folder="brand_logos",
        filename_hint=file.filename or "logo",
    )
    register_storage_asset(
        db, uid, size_bytes=stored["fileSizeBytes"], asset_type="other"
    )
    logo_url = stored["url"]

    db = get_db()
    db.collection("users").document(uid).set(
        {
            "brandKit": {
                "logoUrl": logo_url,
                "logoUpdatedAt": int(time.time()),
            }
        },
        merge=True,
    )

    return {"logoUrl": logo_url}


@app.post("/upload-reference-images")
async def upload_reference_images(
    files: List[UploadFile] = File(...),
    authorization: str | None = Header(default=None),
):
    uid, _email, _claims = require_user(authorization)

    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded.")

    if len(files) > 3:
        raise HTTPException(
            status_code=400, detail="Maximum 3 reference images allowed."
        )

    allowed_types = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
    urls: List[str] = []

    for f in files[:3]:
        ct = (f.content_type or "").lower().strip()

        if ct not in allowed_types:
            raise HTTPException(
                status_code=400, detail=f"Unsupported file type: {ct or 'unknown'}"
            )

        data = await f.read()

        if not data:
            continue

        if len(data) > 8 * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail="Reference image too large. Max 8MB per image."
            )

        db = get_db()
        user_doc = db.collection("users").document(uid).get().to_dict() or {}
        tier, _status = get_tier_and_status(user_doc)
        ensure_storage_available(db, uid, tier, len(data))
        stored = upload_bytes_to_firebase_storage_with_metadata(
            data,
            uid,
            content_type=ct,
            folder="reference_images",
            filename_hint=f.filename or "reference-image",
        )
        register_storage_asset(
            db, uid, size_bytes=stored["fileSizeBytes"], asset_type="image"
        )
        urls.append(stored["url"])

    if not urls:
        raise HTTPException(status_code=400, detail="No valid images uploaded.")

    return {"urls": urls}


# ---------------- Async generation job routes ----------------
@app.post("/image/start", response_model=ProgressStartResponse)
async def start_image_generation(
    payload: AdRequest,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()

    # Prevent duplicate simultaneous image generations and repeated
    # costly retries after server-side failures.
    if not is_admin(claims):
        _check_image_generation_failure_guard(db=db, uid=uid)
        require_no_active_image_generation(db, uid)

    job_id = uuid.uuid4().hex

    db.collection("image_generation_jobs").document(job_id).set(
        {
            "uid": uid,
            "createdAt": int(time.time()),
            "updatedAt": int(time.time()),
            "status": "queued",
            "jobType": "image",
            "progressStage": "queued",
            "progressMessage": IMAGE_PROGRESS["queued"][1],
            "progressPercent": IMAGE_PROGRESS["queued"][0],
            "result": None,
            "error": None,
        }
    )

    background_tasks.add_task(
        _run_image_generation_job,
        job_id,
        payload,
        authorization or "",
    )

    return ProgressStartResponse(
        jobId=job_id,
        status="queued",
    )


@app.get("/image/status/{job_id}")
async def image_generation_status(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    return _read_progress_job(
        get_db(), "image_generation_jobs", job_id, uid, is_admin(claims)
    )


@app.post("/optimizer/start", response_model=ProgressStartResponse)
async def start_optimizer_analysis(
    payload: OptimizeAdRequest,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()
    job_id = uuid.uuid4().hex
    db.collection("optimizer_jobs").document(job_id).set(
        {
            "uid": uid,
            "createdAt": int(time.time()),
            "updatedAt": int(time.time()),
            "status": "queued",
            "jobType": "optimizer",
            "progressStage": "queued",
            "progressMessage": OPTIMIZER_PROGRESS["queued"][1],
            "progressPercent": OPTIMIZER_PROGRESS["queued"][0],
            "result": None,
            "error": None,
        }
    )
    background_tasks.add_task(_run_optimizer_job, job_id, payload, authorization or "")
    return ProgressStartResponse(jobId=job_id, status="queued")


@app.get("/optimizer/status/{job_id}")
async def optimizer_status(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    return _read_progress_job(get_db(), "optimizer_jobs", job_id, uid, is_admin(claims))



@app.post("/optimizer/generate/start", response_model=ProgressStartResponse)
async def start_optimizer_generation(
    payload: GenerateFromOptimizerRequest,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()

    # Prevent simultaneous image generations and repeated costly retries
    # after server-side failures.
    if not is_admin(claims):
        _check_image_generation_failure_guard(db=db, uid=uid)
        require_no_active_image_generation(db, uid)

    job_id = uuid.uuid4().hex

    db.collection("optimizer_jobs").document(job_id).set(
        {
            "uid": uid,
            "createdAt": int(time.time()),
            "updatedAt": int(time.time()),
            "status": "queued",
            "jobType": "optimizer_generation",
            "progressStage": "queued",
            "progressMessage": OPTIMIZER_GENERATION_PROGRESS["queued"][1],
            "progressPercent": OPTIMIZER_GENERATION_PROGRESS["queued"][0],
            "result": None,
            "error": None,
        }
    )

    background_tasks.add_task(
        _run_optimizer_generation_job,
        job_id,
        payload,
        authorization or "",
    )

    return ProgressStartResponse(
        jobId=job_id,
        status="queued",
    )



@app.get("/optimizer/generate/status/{job_id}")
async def optimizer_generation_status(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    return _read_progress_job(get_db(), "optimizer_jobs", job_id, uid, is_admin(claims))



# ---------------- Generate Ad ----------------
@app.post("/generate-ad")
async def generate_ad(
    payload: AdRequest,
    authorization: str | None = Header(default=None),
    progress_job_id: Optional[str] = None,
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)

    db = get_db()

    if not admin:
        _check_image_generation_failure_guard(db=db, uid=uid)

    set_generation_progress(db, "image", progress_job_id, "validated")
    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}

    tier, status = get_tier_and_status(user_doc)

    effective_use_brand_kit = bool(payload.useBrandKit) and (
        admin or tier in BRAND_KIT_TIERS
    )

    set_generation_progress(
        db,
        "image",
        progress_job_id,
        "loading_brand_kit",
    )

    brand_kit = (
        resolve_brand_kit(
            db,
            uid,
            payload.brandKitId,
            user_doc,
        )
        if effective_use_brand_kit
        else {}
    )

    brand_kit_context = build_brand_kit_prompt_context(
        brand_kit
    )

    use_performance_intelligence = bool(
        getattr(payload, "usePerformanceIntelligence", False)
    )
    intelligence_response: Dict[str, Any] = {}

    if use_performance_intelligence:
        if not admin:
            require_pro_or_business(tier)
        try:
            intelligence_response = (
                get_intelligence_generation_profile(uid) or {}
            )
        except Exception as exc:
            print(
                "PERFORMANCE INTELLIGENCE PROFILE LOAD FAILED:",
                repr(exc),
                flush=True,
            )
            intelligence_response = {}

    # Legacy Winner Profile support remains for older frontend clients.
    winner_guidance = (getattr(payload, "winnerGuidance", None) or "").strip()[:1000]
    winner_profile = getattr(payload, "winnerProfile", None)
    winners_apply = getattr(payload, "winnersApply", None)
    winners_influence = getattr(payload, "winnersInfluence", None)

    if (winner_guidance or winner_profile) and not admin:
        require_pro_or_business(tier)

    image_usage_reservation = None
    cap_result = {
        "used": 0,
        "cap": 0,
        "month": None,
        "allowed": True,
    }

    product_name = (payload.product_name or "").strip()[:80]
    if not product_name:
        raise HTTPException(status_code=400, detail="product_name is required.")

    company_name = (payload.companyName or "").strip()[:80]
    description = (payload.description or "").strip()[:3000]
    audience = (payload.audience or "").strip()[:120]
    tone = (payload.tone or "confident").strip()[:40]
    platform = (payload.platform or "Instagram").strip()[:40]
    offer = (payload.offer or "").strip()[:80]

    include_headline = bool(getattr(payload, "includeHeadline", True))
    include_body = bool(getattr(payload, "includeBody", True))
    include_cta = bool(getattr(payload, "includeCta", True))

    logo_mode = str(getattr(payload, "logoMode", "none") or "none").strip().lower()
    if logo_mode not in {"none", "generate", "brand_kit"}:
        logo_mode = "none"

    has_brand_kit_logo = bool(brand_kit.get("logoUrl"))
    if logo_mode == "brand_kit" and not has_brand_kit_logo:
        logo_mode = "none"

    requested_headline = (
        (payload.headline or "").strip()[:50] if include_headline else ""
    )
    requested_primary_text = (
        (payload.primary_text or "").strip()[:150] if include_body else ""
    )
    requested_cta = (
        (payload.cta or "").strip()[:25] if include_cta else ""
    )

    goal = (payload.goal or "Sales").strip()[:30]
    style = (payload.stylePreset or "Minimal").strip()[:30]
    product_type = (payload.productType or "").strip()[:40] or None
    campaign_objective = (payload.campaignObjective or "Auto").strip()[:80]
    selected_brand_template = _selected_brand_image_template(
        brand_kit,
        (getattr(payload, "brandTemplateId", None) or "").strip() or None,
        legacy_enabled=bool(
            effective_use_brand_kit
            and getattr(payload, "useBrandTemplate", False)
        ),
    ) if effective_use_brand_kit else None

    reference_image_urls = _brand_kit_generation_references(
        brand_kit,
        product_name,
        (payload.referenceImageUrls or [])[:3],
        brand_product_name=(getattr(payload, "brandProductName", None) or "").strip()[:120] or None,
        brand_template_id=(
            str(selected_brand_template.get("id"))
            if selected_brand_template
            else None
        ),
        use_brand_template=bool(
            effective_use_brand_kit
            and getattr(payload, "useBrandTemplate", False)
        ),
    )
    reference_image_mode = (payload.referenceImageMode or "product_reference").strip()[
        :40
    ]

    aspect_ratio = size_to_aspect_ratio(payload.imageSize)

    performance_intelligence_line = ""
    if use_performance_intelligence and intelligence_response:
        performance_intelligence_line = (
            inject_performance_intelligence_image(
                "",
                intelligence_response,
                include_headline=include_headline,
                include_cta=include_cta,
            ).strip()
        )
        if performance_intelligence_line:
            performance_intelligence_line = (
                "\n" + performance_intelligence_line
            )

    # Legacy fallback for older clients.
    winners_line = ""
    if not performance_intelligence_line and winner_profile:
        winners_line = inject_winners_structured_image(
            "",
            winner_profile,
            winners_apply,
            winners_influence,
        ).strip()
        if winners_line:
            winners_line = "\n" + winners_line
    elif not performance_intelligence_line and winner_guidance:
        winners_line = (
            "\nPast winners guidance "
            "(use lightly; do NOT mention metrics): "
            f"{winner_guidance}"
        )

    set_generation_progress(db, "image", progress_job_id, "building_prompts")

    locked_scene_text = extract_locked_scene_text(description)
    locked_scene_text_section = build_locked_scene_text_section(
        locked_scene_text
    )

    copy_prompt = f"""Create high-performing ad copy as JSON ONLY.
    
==================================================
PRIORITY ORDER
==================================================

When generating this creative, follow these priorities in order:

1. The user's current request is the highest priority.
   Always satisfy the user's requested product, offer, goal, platform, style,
   and any specific instructions they provide.

2. Use the Brand Kit to maintain consistent branding, colors, typography,
   messaging, voice, personality, and design language.
   Only apply Brand Kit fields that are present.
   Never override the user's current request with Brand Kit defaults.

3. Use Performance Intelligence as optimization guidance only.
   Apply learned patterns when they do not conflict with the user's request
   or Brand Kit. Never copy previous creatives.

4. Follow general advertising best practices to maximize performance while
   maintaining originality and visual quality.
    
COPY PRESERVATION RULES:
- If supplied_headline is not N/A, use it exactly as the headline.
- If supplied_primary_text is not N/A, use it exactly as primary_text.
- If supplied_cta is not N/A, use it exactly as the CTA.
- Do not rewrite, shorten, paraphrase, or replace supplied copy.
- Generate only the copy fields that were left blank.
- include_headline={include_headline}. If false, return headline as an empty string.
- include_body={include_body}. If false, return primary_text as an empty string.
- include_cta={include_cta}. If false, return cta as an empty string.
- These switches control standard advertising copy only. They must never suppress,
  remove, paraphrase, or reinterpret text the user explicitly asks to appear inside
  the scene, such as speech bubbles, signs, labels, packaging, screens, or interface text.

Return one JSON object with:
- headline: string (<= 50 chars)
- primary_text: string (<= 150 chars)
- cta: string (<= 25 chars)
- hooks: array of 3 short strings (each <= 8 words)
- variants: array of 3 objects, each with headline, primary_text, cta

Inputs:
product_name: {product_name}
description: {description}
audience: {audience}
tone: {tone}
platform: {platform}
goal: {goal}
offer: {offer or "N/A"}
supplied_headline: {requested_headline or "N/A"}
supplied_primary_text: {requested_primary_text or "N/A"}
supplied_cta: {requested_cta or "N/A"}

{brand_kit_context}

{performance_intelligence_line or winners_line}
"""

    performance_section = ""
    if performance_intelligence_line:
        performance_section = performance_intelligence_line
    elif winners_line:
        performance_section = f"""
        ==================================================
        LEGACY WINNER PROFILE
        ==================================================

        Use these older winner-profile signals only when compatible with the
        current request and Brand Kit. Never copy a previous advertisement.

        {winners_line}
        """

    headline_instruction = (
        requested_headline
        if requested_headline
        else (
            "Generate one concise headline"
            if include_headline
            else "Do not generate or render a standard advertising headline"
        )
    )
    body_instruction = (
        requested_primary_text
        if requested_primary_text
        else (
            "Generate one concise supporting line if useful"
            if include_body
            else "Do not generate or render standard supporting body copy"
        )
    )
    cta_instruction = (
        requested_cta
        if requested_cta
        else (
            "Choose one concise action-oriented CTA"
            if include_cta
            else "Do not generate or render a standard call-to-action or CTA button"
        )
    )

    visual_prompt = f"""
You are the Creative Director at a world-class advertising agency.

Your job is to design a premium, production-ready advertisement that a Fortune 500 company would confidently run on Meta, Instagram, LinkedIn, TikTok, or Google Display.

The final result should look like it was created by an experienced marketing designer—not AI.

==================================================
CREATIVE BRIEF
==================================================

Company:
{company_name or brand_kit.get("brandName") or product_name}

Product:
{product_name}

Product Description:
{description}

{locked_scene_text_section}

Target Audience:
{audience}

Platform:
{platform}

Campaign Goal:
{goal}

Campaign Objective:
{campaign_objective}

Offer:
{offer or "No promotional offer"}

Exact Creative Copy:

Headline:
{headline_instruction}

Body Text:
{body_instruction}

CTA:
{cta_instruction}

When exact creative copy is supplied:

• Reproduce it exactly.
• Do not paraphrase, rewrite, or replace it.
• Spell every supplied word exactly as written.
• Use the supplied headline, body text, and CTA only once each.
• Headline, Body Text, and CTA selections apply only to standard ad-copy elements.
• Logo Mode applies only to standard logo/brand-mark treatment.
• Always preserve text explicitly requested by the user as part of the scene, including
  speech bubbles, thought bubbles, captions, signs, labels, packaging, computer/phone
  screens, interface text, or other intentional in-scene wording.
• USER-SPECIFIED SCENE TEXT IS VERBATIM CONTENT. Reproduce every explicitly requested
  in-scene word exactly as supplied by the user.
• Never rewrite, shorten, improve, paraphrase, summarize, substitute, autocorrect, or
  creatively reinterpret user-specified scene text.
• Preserve its exact wording, spelling, punctuation, capitalization, numbers, and sequence.
• If the user's requested scene text sounds unusual, awkward, incomplete, or less polished
  than an alternative, render the user's wording anyway. Do not optimize it.
• This verbatim scene-text rule is independent of Headline, Body Text, CTA, and Logo Mode
  selections and has higher priority than general advertising-copy improvements.
• Do not invent an additional standard advertising element when that element is disabled.

Brand Style:
{style}

Tone:
{tone}

==================================================
PRIORITY ORDER
==================================================

When generating this creative, follow these priorities in order:

1. The user's current request is the highest priority.
   Always satisfy the user's requested product, offer, goal, platform, style,
   and any specific instructions they provide.

2. Use the Brand Kit to maintain consistent branding, colors, typography,
   messaging, voice, personality, and design language.
   Only apply Brand Kit fields that are present.
   Never override the user's current request with Brand Kit defaults.

3. Use Performance Intelligence as optimization guidance only.
   Apply learned patterns when they do not conflict with the user's request
   or Brand Kit. Never copy previous creatives.

4. Follow general advertising best practices to maximize performance while
   maintaining originality and visual quality.

==================================================
BRAND KIT
==================================================

{brand_kit_context}

When Brand Kit information is provided:

• Treat the Brand Kit as the established visual identity.
• Use the supplied brand colors throughout the advertisement whenever appropriate.
• The primary color should be the dominant accent color.
• The secondary color should support the design.
• The accent color should be used for buttons, highlights, badges, or supporting elements.
• Keep the overall advertisement visually consistent with the Brand Kit.
• Do not ignore supplied brand colors unless the user specifically requests a different style.

When Brand Kit fonts are provided:

• Use the specified headline font style for major headlines.
• Use the specified body font style for supporting text.
• Use the CTA font style for buttons.
• If the exact font is unavailable, closely match its visual appearance.

Logo Mode:
{logo_mode}

Logo behavior:
{"Do not invent, generate, or render a standard logo, wordmark, monogram, or brand mark anywhere in the advertisement. Continue using all other enabled Brand Kit guidance." if logo_mode == "none" else ("Create one simple, tasteful, original logo or wordmark based on the supplied company or product name. Keep it small, readable, and secondary to the main creative. Do not imitate a known brand or trademark." if logo_mode == "generate" else "Use the supplied Brand Kit logo as the only standard logo. Preserve it accurately, keep it sharp and legible, never stretch/crop/recolor/distort it, and place it as subtle professional brand identification occupying less than 10% unless specifically requested.")}

If reference images are provided, use them as visual guidance.

Reference image mode:
{reference_image_mode}

Brand Template Reference for this generation:
{(f"Enabled — template '{selected_brand_template.get('name')}'. This is a reusable advertising layout/style reference, not the advertised product. Consistency mode: {selected_brand_template.get('consistency')}. Template-specific direction: {selected_brand_template.get('creativeDirection') or 'None provided'}. Follow the selected template only to the degree requested while replacing its old subjects and advertising text with the current request." if selected_brand_template else "Not enabled for this generation.")}

If reference mode is product_reference, preserve the product, packaging, app screen, or object identity from the uploaded product references as closely as possible. A separately enabled Brand Template Reference is for layout/style only and must never be treated as the advertised product.

If reference mode is style_inspiration, use the references only for composition, mood, lighting, framing, and design inspiration. Do not copy the reference image directly.

{performance_section}

==================================================
DESIGN REQUIREMENTS
==================================================

Create a complete advertisement—not just a product render.

The finished advertisement should be visually indistinguishable from a professionally designed digital advertisement created by a senior advertising designer using Adobe Photoshop.

Every design decision should reflect modern advertising best practices and commercial-quality graphic design.

The design should include:

• A premium hero product
• Professional advertising layout
• Clean modern composition
• Authentic commercial photography
• Luxury lighting
• Elegant spacing
• Strong visual hierarchy
• Professional marketing typography
• Standard ad elements:
    - Headline: {"Include one clear headline." if include_headline else "Do not add a standard advertising headline."}
    - Body Text: {"Include one supporting line if useful." if include_body else "Do not add standard supporting body copy."}
    - CTA: {"Include one professionally designed CTA/button when appropriate. Keep it prominent, readable, modern, and consistent with enabled Brand Kit colors." if include_cta else "Do not add a standard CTA, CTA button, or action label."}
    - Logo: {"Do not include a standard logo or brand mark." if logo_mode == "none" else ("Generate one simple original logo or wordmark." if logo_mode == "generate" else "Use the supplied Brand Kit logo tastefully and accurately.")}
• Explicitly requested in-scene text remains independent from these selections and must still be rendered when requested.
• One offer badge if appropriate and compatible with the user's selected standard elements

==================================================
VISUAL HIERARCHY
==================================================

Priority order:

1. Product or primary requested subject
2. Brand identity
3. {"Headline" if include_headline else "Explicitly requested scene content"}
4. Offer
5. {"CTA" if include_cta else "Supporting visual composition"}

Do not reserve layout space for disabled standard ad elements.

The product or primary requested subject should remain the visual focus of the composition.

Typography should complement the subject—not overpower it.

==================================================
TYPOGRAPHY
==================================================

Use real English words.

Every word must be correctly spelled.

Typography should be clean, elegant, readable, and professionally typeset.

Avoid excessive text.

Never use placeholder or meaningless text.

==================================================
ART DIRECTION
==================================================

The advertisement should feel:

Premium

Modern

Trustworthy

Professional

Commercial

Photorealistic

Visually balanced

Use realistic shadows, reflections, textures, depth of field, and studio-quality lighting.

==================================================
NEGATIVE REQUIREMENTS
==================================================

Do not include:

Watermarks

Stock photo watermarks

Distorted products

Duplicate products

Clutter

Busy backgrounds

Unnecessary props

Unrealistic lighting

Cheap clip art

Messy layouts

==================================================
FINAL GOAL
==================================================

Create an advertisement that looks ready to publish immediately as a paid social advertisement.

It should be visually impressive enough to appear in a professional design portfolio.

""".strip()

    async def _gen_copy():
        try:
            resp = await asyncio.to_thread(
                lambda: client.chat.completions.create(
                    model=OPENAI_TEXT_MODEL,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are an expert direct-response ad copywriter. "
                                "Output ONLY valid JSON."
                            ),
                        },
                        {
                            "role": "user",
                            "content": copy_prompt,
                        },
                    ],
                    max_completion_tokens=450,
                )
            )
            raw = (resp.choices[0].message.content or "").strip()
            obj = _extract_json_object(raw)
            if not obj or "headline" not in obj:
                return {
                    "headline": (product_name or "Ad Headline")[:50],
                    "primary_text": raw[:150],
                    "cta": "Learn More",
                    "hooks": [],
                    "variants": [],
                    "_raw": raw,
                }
            obj.setdefault("headline", product_name or "Ad Headline")
            obj.setdefault("primary_text", "")
            obj.setdefault("cta", "Learn More")
            obj.setdefault("hooks", [])
            obj.setdefault("variants", [])

            if not include_headline:
                obj["headline"] = ""
            elif requested_headline:
                obj["headline"] = requested_headline
            else:
                obj["headline"] = str(
                    obj.get("headline") or product_name or "Ad Headline"
                ).strip()[:50]

            if not include_body:
                obj["primary_text"] = ""
            elif requested_primary_text:
                obj["primary_text"] = requested_primary_text
            else:
                obj["primary_text"] = str(obj.get("primary_text") or "").strip()[:150]

            if not include_cta:
                obj["cta"] = ""
            elif requested_cta:
                obj["cta"] = requested_cta
            else:
                obj["cta"] = str(obj.get("cta") or "Learn More").strip()[:25]

            raw_variants = obj.get("variants")
            normalized_variants = []
            if isinstance(raw_variants, list):
                for variant in raw_variants[:3]:
                    if not isinstance(variant, dict):
                        continue
                    normalized_variants.append(
                        {
                            "headline": (
                                str(variant.get("headline") or obj["headline"]).strip()[:50]
                                if include_headline else ""
                            ),
                            "primary_text": (
                                str(variant.get("primary_text") or obj["primary_text"]).strip()[:150]
                                if include_body else ""
                            ),
                            "cta": (
                                str(variant.get("cta") or obj["cta"]).strip()[:25]
                                if include_cta else ""
                            ),
                        }
                    )
            obj["variants"] = normalized_variants

            return obj
        except Exception as exc:
            print("AD COPY GENERATION ERROR:", repr(exc), flush=True)

            raise HTTPException(
                status_code=503,
                detail=(
                    "ADGen could not prepare the ad copy right now. "
                    "Your image credit was not used. Please try again shortly."
                ),
            ) from exc

    async def _gen_image_and_upload():
        try:
            img_bytes = await asyncio.to_thread(
                lambda: generate_gpt_image_bytes(
                    prompt=visual_prompt,
                    size=payload.imageSize or "1024x1024",
                    input_image_url=(
                        brand_kit.get("logoUrl")
                        if logo_mode == "brand_kit"
                        else None
                    ),
                    input_image_urls=reference_image_urls,
                )
            )
            if not admin:
                ensure_storage_available(db, uid, tier, len(img_bytes))
            set_generation_progress(db, "image", progress_job_id, "uploading_creative")
            stored = upload_png_to_firebase_storage(img_bytes, uid)
            register_storage_asset(
                db, uid, size_bytes=stored["fileSizeBytes"], asset_type="image"
            )
            return stored
        except Exception as exc:
            print(
                "IMAGE GENERATION ERROR:",
                repr(exc),
                flush=True,
            )

            raise HTTPException(
                status_code=503,
                detail=public_image_generation_error(exc),
            ) from exc

    # Reserve usage only after request validation, Brand Kit resolution,
    # Performance Intelligence loading, and prompt construction have completed.
    # This prevents validation/setup failures from consuming a credit.
    if not admin:
        allowed_statuses = {"active", "trialing"}
        if status not in allowed_statuses and tier not in (None, "trial_monthly"):
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )

        cap_result = check_and_increment_usage(db, uid, tier)

        if not cap_result["allowed"]:
            track_event(
                db,
                uid,
                "usage.limit_reached",
                event_id=(
                    f"images:{cap_result.get('periodKey') or cap_result.get('month')}:limit"
                ),
                metadata={
                    "resource": "images",
                    "used": cap_result.get("used"),
                    "cap": cap_result.get("cap"),
                },
            )

            create_usage_notifications(
                db,
                uid,
                resource="images",
                used=int(cap_result.get("used") or 0),
                cap=int(cap_result.get("cap") or 0),
                period_key=(cap_result.get("periodKey") or cap_result.get("month")),
                link="/account",
            )

            raise HTTPException(
                status_code=429,
                detail={
                    "message": (
                        "You’ve reached your monthly ad generation "
                        "limit. Upgrade to continue."
                    ),
                    "used": cap_result["used"],
                    "cap": cap_result["cap"],
                    "month": cap_result["month"],
                    "upgradePath": "/account",
                },
            )

        image_usage_reservation = cap_result

        create_usage_notifications(
            db,
            uid,
            resource="images",
            used=int(cap_result.get("used") or 0),
            cap=int(cap_result.get("cap") or 0),
            period_key=cap_result.get("periodKey") or cap_result.get("month"),
            link="/account",
        )
    else:
        cap_result = {"used": 0, "cap": 0, "month": None, "allowed": True}

    try:
        set_generation_progress(db, "image", progress_job_id, "generating_creative")
        copy_obj, image_asset = await asyncio.gather(_gen_copy(), _gen_image_and_upload())
        image_url = image_asset["url"]

        set_generation_progress(db, "image", progress_job_id, "saving_library")
        image_job_id = uuid.uuid4().hex
        try:
            db.collection("image_jobs").document(image_job_id).set(
                {
                    "uid": uid,
                    "createdAt": int(time.time()),
                    "status": "succeeded",
                    "source": "ad_generator",
                    "firstGenerationTrackingEligible": True,
                    "productName": product_name,
                    "description": description,
                    "audience": audience,
                    "tone": tone,
                    "platform": platform,
                    "goal": goal,
                    "offer": offer,
                    "stylePreset": style,
                    "productType": product_type,
                    "aspectRatio": aspect_ratio,
                    "campaignObjective": campaign_objective,
                    "referenceImageUrls": reference_image_urls,
                    "referenceImageMode": reference_image_mode,
                    "referenceImageCount": len(reference_image_urls),
                    "useBrandKit": effective_use_brand_kit,
                    "brandKitId": (
                        getattr(payload, "brandKitId", None)
                        if effective_use_brand_kit
                        else None
                    ),
                    "brandKitUsed": bool(brand_kit_context),
                    "brandProductName": (
                        (getattr(payload, "brandProductName", None) or "").strip() or None
                    ),
                    "brandTemplateUsed": bool(selected_brand_template),
                    "brandTemplateId": (
                        str(selected_brand_template.get("id"))
                        if selected_brand_template
                        else None
                    ),
                    "brandTemplateName": (
                        str(selected_brand_template.get("name") or "")
                        if selected_brand_template
                        else None
                    ),
                    "brandKitLogoUsed": bool(
                        logo_mode == "brand_kit" and brand_kit.get("logoUrl")
                    ),
                    "creativeElements": {
                        "headline": include_headline,
                        "body": include_body,
                        "cta": include_cta,
                        "logoMode": logo_mode,
                    },
                    "useMyWinners": bool(winner_profile),
                    "visualPrompt": visual_prompt,
                    "imageUrl": image_url,
                    "storagePath": image_asset.get("storagePath"),
                    "fileSizeBytes": image_asset.get("fileSizeBytes"),
                    "contentType": image_asset.get("contentType"),
                    "storageState": "active",
                    "copy": copy_obj,
                    "error": None,
                    "usage": {
                        "used": cap_result.get("used"),
                        "cap": cap_result.get("cap"),
                        "month": cap_result.get("month"),
                        "remaining": max(
                            0, (cap_result.get("cap") or 0) - (cap_result.get("used") or 0)
                        ),
                    },
                    "usePerformanceIntelligence": use_performance_intelligence,
                    "performanceIntelligence": (
                        {
                            "confidence": intelligence_response.get("confidence", 0),
                            "evidenceCount": intelligence_response.get("evidenceCount", 0),
                            "qualifiedCount": intelligence_response.get("qualifiedCount", 0),
                            "positiveCount": intelligence_response.get("positiveCount", 0),
                        }
                        if use_performance_intelligence
                        else None
                    ),
                    "winnerProfile": winner_profile or None,
                    "winnersApply": winners_apply or None,
                    "winnersInfluence": (
                        winners_influence if winners_influence is not None else None
                    ),
                    "winnerGuidance": winner_guidance or None,
                    "model": OPENAI_IMAGE_MODEL,
                }
            )
            track_event(
                db,
                uid,
                "creative.generated",
                event_id=f"image:{image_job_id}:generated",
                metadata={
                    "creativeId": image_job_id,
                    "creativeType": "image",
                    "source": "ad_generator",
                    "platform": platform,
                    "stylePreset": style,
                    "aspectRatio": aspect_ratio,
                    "usedBrandKit": bool(brand_kit_context),
                    "usedPerformanceIntelligence": use_performance_intelligence,
                },
            )
        except Exception:
            pass

        legacy_text = (
            f"{copy_obj.get('headline','')}\n\n"
            f"{copy_obj.get('primary_text','')}\n\n"
            f"CTA: {copy_obj.get('cta','')}"
        ).strip()

        return {
            "text": legacy_text,
            "copy": copy_obj,
            "imageUrl": image_url,
            "imageJobId": image_job_id,
            "meta": {
                "goal": goal,
                "stylePreset": style,
                "offer": offer,
                "productType": product_type,
            },
            "usage": {
                "used": cap_result.get("used"),
                "cap": cap_result.get("cap"),
                "month": cap_result.get("month"),
                "remaining": max(
                    0, (cap_result.get("cap") or 0) - (cap_result.get("used") or 0)
                ),
            },
        }

    except HTTPException:
        if not admin and image_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="images",
                reservation=image_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="generate_ad",
            )
        raise

    except Exception as exc:
        if not admin and image_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="images",
                reservation=image_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="generate_ad",
            )

        print(
            "IMAGE GENERATION ERROR:",
            repr(exc),
            flush=True,
        )

        raise HTTPException(
            status_code=503,
            detail=public_image_generation_error(exc),
        ) from exc


# ---------------- Optimize Ad (Pro/Business only, CONSUMES optimizer usage) ----------------
@app.post("/optimize-ad", response_model=OptimizeAdResponse)
async def optimize_ad(
    payload: OptimizeAdRequest,
    authorization: str | None = Header(default=None),
    progress_job_id: Optional[str] = None,
):
    """
    Creative Performance Optimizer.

    Existing access and usage behavior is intentionally preserved:
    - Starter, Pro, and Business may run the Optimizer
    - Starter is limited to Manual Upload and Library sources
    - Pro and Business may also use Google Ads and Meta Ads
    - Admin bypass
    - One optimizer_runs unit reserved per analysis
    - Failed analyses roll the reserved unit back
    - No image credit is consumed here
    """
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)

    db = get_db()
    set_generation_progress(db, "optimizer", progress_job_id, "validated")

    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}
    tier, status = get_tier_and_status(user_doc)

    if not admin:
        allowed_statuses = {"active", "trialing"}
        if status not in allowed_statuses and tier not in (None, "trial_monthly"):
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )
        require_optimizer(tier)

        normalized_source = str(
            getattr(payload, "analysis_source", None) or "manual"
        ).strip().lower()

        if (
            tier == "starter_monthly"
            and normalized_source not in {"manual", "library"}
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "message": (
                        "Starter includes Manual Upload and Library optimization. "
                        "Upgrade to Pro to use Google Ads or Meta Ads sources."
                    ),
                    "analysisSource": normalized_source,
                    "allowedSources": ["manual", "library"],
                    "upgradePath": "/subscribe?upgrade=1",
                },
            )

    optimizer_usage_reservation = None
    if not admin:
        optimizer_usage_reservation = check_and_increment_resource(
            db,
            uid,
            tier,
            "optimizer_runs",
            1,
        )

        if not optimizer_usage_reservation.get("allowed"):
            create_usage_notifications(
                db,
                uid,
                resource="optimizer",
                used=int(optimizer_usage_reservation.get("used") or 0),
                cap=int(optimizer_usage_reservation.get("cap") or 0),
                period_key=(
                    optimizer_usage_reservation.get("periodKey")
                    or optimizer_usage_reservation.get("month")
                ),
                link="/optimizer",
            )
            raise HTTPException(
                status_code=429,
                detail={
                    "message": "You’ve reached your monthly Optimizer limit.",
                    "used": optimizer_usage_reservation.get("used"),
                    "cap": optimizer_usage_reservation.get("cap"),
                    "remaining": optimizer_usage_reservation.get("remaining"),
                    "periodEnd": optimizer_usage_reservation.get("periodEnd"),
                    "upgradePath": "/account",
                },
            )

        create_usage_notifications(
            db,
            uid,
            resource="optimizer",
            used=int(optimizer_usage_reservation.get("used") or 0),
            cap=int(optimizer_usage_reservation.get("cap") or 0),
            period_key=(
                optimizer_usage_reservation.get("periodKey")
                or optimizer_usage_reservation.get("month")
            ),
            link="/optimizer",
        )

    set_generation_progress(db, "optimizer", progress_job_id, "loading_brand_kit")
    brand_kit = (
        resolve_brand_kit(db, uid, getattr(payload, "brandKitId", None), user_doc)
        if getattr(payload, "useBrandKit", True)
        else {}
    )
    brand_kit_context = build_brand_kit_prompt_context(brand_kit)

    product_name = (payload.product_name or "").strip()[:80]
    description = (payload.description or "").strip()[:3000]
    audience = (payload.audience or "").strip()[:120]
    tone = (payload.tone or "confident").strip()[:40]
    offer = (payload.offer or "").strip()[:80]
    goal = (payload.goal or "Sales").strip()[:30]
    platform = (payload.platform or "meta").strip()[:20]
    analysis_source = (getattr(payload, "analysis_source", None) or "manual").strip()
    source_label = (getattr(payload, "source_label", None) or "").strip()[:160]

    metrics = payload.metrics.model_dump() if payload.metrics else {}
    creative_urls = payload.creative_image_urls or []

    include_headline = bool(getattr(payload, "include_headline", True))
    include_body = bool(getattr(payload, "include_body", True))
    include_cta = bool(getattr(payload, "include_cta", True))
    logo_mode = str(getattr(payload, "logo_mode", "none") or "none").strip().lower()
    if logo_mode not in {"none", "generate", "brand_kit"}:
        logo_mode = "none"
    structure_source = str(
        getattr(payload, "structure_source", "inferred") or "inferred"
    ).strip().lower()
    if structure_source not in {"known", "inferred", "user_confirmed"}:
        structure_source = "inferred"

    set_generation_progress(db, "optimizer", progress_job_id, "analyzing_creative")
    creative_analysis = (
        await analyze_uploaded_creatives(creative_urls) if creative_urls else ""
    )

    extra = {
        "analysis_source": analysis_source,
        "source_label": source_label,
        "source_campaign_id": getattr(payload, "source_campaign_id", None),
        "source_ad_id": getattr(payload, "source_ad_id", None),
        "source_creative_id": getattr(payload, "source_creative_id", None),
        "flight_start": payload.flight_start,
        "flight_end": payload.flight_end,
        "placements": payload.placements,
        "objective": payload.objective,
        "audience_size": payload.audience_size,
        "budget_type": payload.budget_type,
        "conversion_event": payload.conversion_event,
        "geo": payload.geo,
        "device": payload.device,
    }

    set_generation_progress(db, "optimizer", progress_job_id, "evaluating_performance")

    optimizer_prompt = f"""
You are ADGen's Creative Performance Optimizer.

Analyze ONE selected creative or advertisement and answer:
"What should the advertiser change right now?"

This is not a historical pattern report. Do not recreate Performance Intelligence.
Performance Intelligence may support ADGen elsewhere, but this analysis must stay
focused on the selected creative, its current copy, context, visual execution,
and available performance metrics.

Return ONLY valid JSON. Do not include markdown or commentary.

SOURCE:
analysis_source: {analysis_source}
source_label: {source_label or "Not provided"}

CAMPAIGN CONTEXT:
product_name: {product_name}
description: {description}
audience: {audience}
tone: {tone}
platform: {platform}
goal: {goal}
offer: {offer or "N/A"}
audience_temp: {payload.audience_temp}
notes: {payload.notes or ""}

{brand_kit_context}

EXTRA CONTEXT JSON:
{json.dumps(extra)}

CREATIVE ANALYSIS:
{creative_analysis or "No uploaded creative was available. Analyze the supplied copy and context."}

CURRENT CREATIVE:
headline: {payload.current_headline or ""}
primary_text: {payload.current_primary_text or ""}
cta: {payload.current_cta or ""}
image_prompt_or_notes: {payload.current_image_prompt or ""}

CURRENT CREATIVE STRUCTURE:
headline_enabled: {include_headline}
body_text_enabled: {include_body}
cta_enabled: {include_cta}
logo_mode: {logo_mode}
structure_source: {structure_source}

Structure interpretation:
- "known" means ADGen saved the structure with the original Library generation.
- "inferred" means the structure was inferred from an external/manual source and may be imperfect.
- "user_confirmed" means the advertiser explicitly confirmed or changed the structure.
- Treat disabled elements as intentional design choices, not automatically as defects.

PERFORMANCE METRICS JSON:
{json.dumps(metrics)}

ANALYSIS RULES:
- Diagnose this specific creative, not the account as a whole.
- Use metrics when supplied. If metrics are missing, perform a creative audit.
- Focus recommendations on creative variables: hook, visual hierarchy, offer
  clarity, readability, product prominence, CTA strategy, brand consistency,
  audience-message fit, and platform suitability.
- Do not lower a score or call an element "missing" solely because Headline,
  Body Text, CTA, or Logo was intentionally disabled in CURRENT CREATIVE STRUCTURE.
- Evaluate the effectiveness of the structure the advertiser actually chose.
- You MAY recommend testing an intentionally disabled element when the supplied
  performance evidence or campaign goal provides a clear strategic reason.
  Frame that as an optional test/recommendation, never as a correction of an error.
- For inferred structure, acknowledge uncertainty internally and avoid strong
  claims that depend on knowing whether an element was intentionally omitted.
- Still return improved_headline, improved_primary_text, and improved_cta as
  useful suggested copy. They are suggestions only; downstream generation will
  render them only when the corresponding element is enabled by the user.
- Do not recommend bid, budget, keyword, or campaign-structure changes unless
  needed to explain why a metric alone cannot prove a creative issue.
- Never invent historical winner data or expected lift percentages.
- Do not make unsupported claims or guarantees.
- If Brand Kit data exists, evaluate consistency against only the supplied fields.
- improved_headline must be 50 characters or fewer.
- improved_primary_text must be 150 characters or fewer.
- improved_cta must be 25 characters or fewer.
- improved_cta must be one of: Shop Now, Learn More, Sign Up, Get Offer,
  Download, Contact Us, Book Now.
- confidence must be exactly low, medium, or high.
- overall_score must be an integer from 0 through 100.
- audit_dimensions must contain exactly these six dimensions:
  Attention, Message Clarity, Visual Hierarchy, CTA & Offer,
  Brand Consistency, Platform Fit.
- For CTA & Offer, if CTA is intentionally disabled, score the clarity of the
  offer/action strategy without penalizing the creative simply for lacking a CTA button.
- Each audit dimension must include:
  name, score (0-100), status (strong, watch, or weak), finding.
- priority_recommendations must contain exactly three items ordered by impact.
- Each priority recommendation must include:
  title, reason, action, impact (low, medium, or high).
- recommended_structure must recommend the best Version 2 structure using:
  headline (boolean), body (boolean), cta (boolean),
  logo_mode (none, generate, or brand_kit),
  headline_reason, body_reason, cta_reason, logo_reason.
- Make structure recommendations only when supported by the creative, campaign
  goal, or performance evidence. If evidence is weak or ambiguous, preserve the
  advertiser's current confirmed/inferred selection instead of changing it.
- A recommendation is advisory only. Never assume the user accepted it.
- For logo_mode, do not recommend brand_kit unless Brand Kit context is actually
  available. Prefer none over inventing a generated logo when there is no clear
  strategic reason to add one.
- Keep each structure reason concise and practical (<= 180 characters).
- likely_issues and recommended_changes remain concise arrays for compatibility.
- improved_image_prompt must describe a complete, publish-ready advertisement
  and preserve the same product and campaign intent.
- improved_image_prompt must be 3000 characters or fewer.

Return exactly these keys:
summary,
overall_score,
biggest_opportunity,
audit_dimensions,
priority_recommendations,
recommended_structure,
likely_issues,
recommended_changes,
improved_headline,
improved_primary_text,
improved_cta,
improved_image_prompt,
confidence
""".strip()

    try:
        set_generation_progress(
            db,
            "optimizer",
            progress_job_id,
            "building_recommendations",
        )

        async def _request_optimizer_json(max_tokens: int):
            return await asyncio.to_thread(
                lambda: client.chat.completions.create(
                    model=OPENAI_TEXT_MODEL,
                    response_format={"type": "json_object"},
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Return only valid JSON. Diagnose one creative and provide "
                                "specific, prioritized creative actions."
                            ),
                        },
                        {"role": "user", "content": optimizer_prompt},
                    ],
                    max_completion_tokens=max_tokens,
                )
            )

        # The Optimizer response is substantially larger than standard ad copy
        # because it includes six audit dimensions, three priority recommendations,
        # improved copy, and a full image prompt. A response that hits the token
        # ceiling can be cut off before the closing brace even when JSON mode is on.
        resp = await _request_optimizer_json(2000)

        choice = resp.choices[0]
        raw = (choice.message.content or "").strip()
        finish_reason = getattr(choice, "finish_reason", None)
        obj = _extract_json_object(raw)

        if not obj or "improved_headline" not in obj:
            print(
                "OPTIMIZER JSON PARSE WARNING:",
                {
                    "jobId": progress_job_id,
                    "finishReason": finish_reason,
                    "responseLength": len(raw),
                    "hasOpeningBrace": raw.lstrip().startswith("{"),
                    "hasClosingBrace": raw.rstrip().endswith("}"),
                },
                flush=True,
            )

            # One automatic retry uses the exact same Optimizer prompt and model
            # instructions, with only a larger output allowance. This protects
            # against occasional truncation without changing analysis behavior.
            retry_resp = await _request_optimizer_json(3000)
            retry_choice = retry_resp.choices[0]
            retry_raw = (retry_choice.message.content or "").strip()
            retry_finish_reason = getattr(retry_choice, "finish_reason", None)
            retry_obj = _extract_json_object(retry_raw)

            if retry_obj and "improved_headline" in retry_obj:
                resp = retry_resp
                raw = retry_raw
                obj = retry_obj
            else:
                print(
                    "OPTIMIZER JSON RETRY FAILED:",
                    {
                        "jobId": progress_job_id,
                        "finishReason": retry_finish_reason,
                        "responseLength": len(retry_raw),
                        "hasOpeningBrace": retry_raw.lstrip().startswith("{"),
                        "hasClosingBrace": retry_raw.rstrip().endswith("}"),
                    },
                    flush=True,
                )
                raise HTTPException(
                    status_code=502,
                    detail="Optimizer returned invalid JSON.",
                )

        obj.setdefault(
            "summary",
            "ADGen identified the most important creative changes to test next.",
        )

        try:
            obj["overall_score"] = max(
                0,
                min(100, int(obj.get("overall_score", 70))),
            )
        except (TypeError, ValueError):
            obj["overall_score"] = 70

        obj["biggest_opportunity"] = str(
            obj.get("biggest_opportunity") or "Creative clarity"
        ).strip()[:120]

        allowed_dimension_names = [
            "Attention",
            "Message Clarity",
            "Visual Hierarchy",
            "CTA & Offer",
            "Brand Consistency",
            "Platform Fit",
        ]
        raw_dimensions = obj.get("audit_dimensions")
        if not isinstance(raw_dimensions, list):
            raw_dimensions = []

        dimension_map = {}
        for item in raw_dimensions:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name not in allowed_dimension_names:
                continue
            try:
                score = max(0, min(100, int(item.get("score", 70))))
            except (TypeError, ValueError):
                score = 70
            status_value = str(item.get("status") or "").strip().lower()
            if status_value not in {"strong", "watch", "weak"}:
                status_value = "strong" if score >= 80 else "watch" if score >= 60 else "weak"
            dimension_map[name] = {
                "name": name,
                "score": score,
                "status": status_value,
                "finding": str(item.get("finding") or "Review this area before the next test.").strip()[:260],
            }

        obj["audit_dimensions"] = [
            dimension_map.get(
                name,
                {
                    "name": name,
                    "score": 70,
                    "status": "watch",
                    "finding": "Review this area before the next test.",
                },
            )
            for name in allowed_dimension_names
        ]

        raw_priorities = obj.get("priority_recommendations")
        if not isinstance(raw_priorities, list):
            raw_priorities = []

        priorities = []
        for item in raw_priorities[:3]:
            if not isinstance(item, dict):
                continue
            impact = str(item.get("impact") or "medium").strip().lower()
            if impact not in {"low", "medium", "high"}:
                impact = "medium"
            priorities.append(
                {
                    "title": str(item.get("title") or "Improve creative clarity").strip()[:100],
                    "reason": str(item.get("reason") or "This is limiting the creative's effectiveness.").strip()[:260],
                    "action": str(item.get("action") or "Create a clearer Version 2.").strip()[:300],
                    "impact": impact,
                }
            )

        while len(priorities) < 3:
            priorities.append(
                {
                    "title": "Strengthen the next test",
                    "reason": "The current creative has an opportunity for clearer execution.",
                    "action": "Apply one focused creative change and compare it against the current version.",
                    "impact": "medium",
                }
            )
        obj["priority_recommendations"] = priorities

        raw_structure = obj.get("recommended_structure")
        if not isinstance(raw_structure, dict):
            raw_structure = {}

        recommended_logo_mode = str(
            raw_structure.get("logo_mode") or logo_mode
        ).strip().lower()
        if recommended_logo_mode not in {"none", "generate", "brand_kit"}:
            recommended_logo_mode = logo_mode

        # The optimizer only knows Brand Kit details when Brand Kit context
        # was actually loaded. Never suggest an unavailable Brand Kit logo.
        if recommended_logo_mode == "brand_kit" and not brand_kit_context:
            recommended_logo_mode = logo_mode if logo_mode != "brand_kit" else "none"

        obj["recommended_structure"] = {
            "headline": bool(
                raw_structure.get("headline")
                if isinstance(raw_structure.get("headline"), bool)
                else include_headline
            ),
            "body": bool(
                raw_structure.get("body")
                if isinstance(raw_structure.get("body"), bool)
                else include_body
            ),
            "cta": bool(
                raw_structure.get("cta")
                if isinstance(raw_structure.get("cta"), bool)
                else include_cta
            ),
            "logo_mode": recommended_logo_mode,
            "headline_reason": str(
                raw_structure.get("headline_reason")
                or (
                    "Preserve the current headline structure unless a focused test is warranted."
                )
            ).strip()[:180],
            "body_reason": str(
                raw_structure.get("body_reason")
                or (
                    "Preserve the current body-text structure unless a focused test is warranted."
                )
            ).strip()[:180],
            "cta_reason": str(
                raw_structure.get("cta_reason")
                or (
                    "Preserve the current CTA structure unless a focused test is warranted."
                )
            ).strip()[:180],
            "logo_reason": str(
                raw_structure.get("logo_reason")
                or (
                    "Preserve the current logo treatment unless a focused test is warranted."
                )
            ).strip()[:180],
        }

        for field_name in ("likely_issues", "recommended_changes"):
            value = obj.get(field_name, [])
            if isinstance(value, dict):
                value = list(value.values())
            elif isinstance(value, str):
                value = [value]
            elif not isinstance(value, list):
                value = []
            obj[field_name] = [str(x).strip() for x in value if str(x).strip()][:8]

        obj["improved_headline"] = str(
            obj.get("improved_headline") or product_name or "A Stronger Version"
        ).strip()[:50]

        obj["improved_primary_text"] = str(
            obj.get("improved_primary_text")
            or "A clearer message and stronger reason to act."
        ).strip()[:150]

        allowed_ctas = {
            "Shop Now",
            "Learn More",
            "Sign Up",
            "Get Offer",
            "Download",
            "Contact Us",
            "Book Now",
        }
        cta = str(obj.get("improved_cta") or "Learn More").strip()
        obj["improved_cta"] = cta if cta in allowed_ctas else "Learn More"

        obj["improved_image_prompt"] = str(
            obj.get("improved_image_prompt")
            or (
                "Create a polished paid-social advertisement that preserves the "
                "same product and campaign intent while improving clarity, hierarchy, "
                "readability, CTA visibility, and commercial quality."
            )
        ).strip()[:3000]

        confidence = str(obj.get("confidence") or "medium").strip().lower()
        obj["confidence"] = confidence if confidence in {"low", "medium", "high"} else "medium"

        set_generation_progress(
            db,
            "optimizer",
            progress_job_id,
            "saving_results",
        )
        track_event(
            db,
            uid,
            "optimizer.completed",
            event_id=f"optimizer:{progress_job_id or uuid.uuid4().hex}:completed",
            metadata={
                "overallScore": obj.get("overall_score"),
                "confidence": obj.get("confidence"),
                "source": analysis_source,
                "creativeStructure": {
                    "headline": include_headline,
                    "body": include_body,
                    "cta": include_cta,
                    "logoMode": logo_mode,
                    "source": structure_source,
                },
            },
        )
        return OptimizeAdResponse(**obj)

    except HTTPException:
        if not admin and optimizer_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="optimizer_runs",
                reservation=optimizer_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="optimize_ad",
            )
        raise
    except Exception as exc:
        if not admin and optimizer_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="optimizer_runs",
                reservation=optimizer_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="optimize_ad",
            )
        print("OPTIMIZER ANALYSIS ERROR:", repr(exc), flush=True)

        raise HTTPException(
            status_code=503,
            detail=(
                "ADGen could not complete the analysis right now. "
                "Your Optimizer run was not used. Please try again shortly."
            ),
        ) from exc


# ---------------- Generate New Creative from Optimizer (Pro/Business only, CONSUMES usage) ----------------
@app.post("/generate-from-optimizer")
async def generate_from_optimizer(
    payload: GenerateFromOptimizerRequest,
    authorization: str | None = Header(default=None),
    progress_job_id: Optional[str] = None,
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)

    db = get_db()

    if not admin:
        _check_image_generation_failure_guard(db=db, uid=uid)

    set_generation_progress(
        db, "optimizer_generation", progress_job_id, "validated"
    )
    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}
    set_generation_progress(
        db, "optimizer_generation", progress_job_id, "loading_brand_kit"
    )
    brand_kit = (
        resolve_brand_kit(db, uid, payload.brandKitId, user_doc)
        if payload.useBrandKit
        else {}
    )
    brand_kit_context = build_brand_kit_prompt_context(brand_kit)
    tier, status = get_tier_and_status(user_doc)

    include_headline = bool(getattr(payload, "includeHeadline", True))
    include_body = bool(getattr(payload, "includeBody", True))
    include_cta = bool(getattr(payload, "includeCta", True))
    logo_mode = str(getattr(payload, "logoMode", "none") or "none").strip().lower()
    if logo_mode not in {"none", "generate", "brand_kit"}:
        logo_mode = "none"

    has_brand_kit_logo = bool(brand_kit.get("logoUrl"))
    if logo_mode == "brand_kit" and not has_brand_kit_logo:
        logo_mode = "none"

    effective_headline = (
        (payload.improved_headline or "").strip()[:50] if include_headline else ""
    )
    effective_primary_text = (
        (payload.improved_primary_text or "").strip()[:150] if include_body else ""
    )
    effective_cta = (
        (payload.improved_cta or "").strip()[:25] if include_cta else ""
    )

    image_usage_reservation = None
    cap_result = {
        "used": 0,
        "cap": 0,
        "month": None,
        "allowed": True,
    }

    aspect_ratio = size_to_aspect_ratio(payload.imageSize)

    product_name = (
        getattr(payload, "product_name", None)
        or getattr(payload, "productName", None)
        or ""
    ).strip()[:80]
    description = (getattr(payload, "description", None) or "").strip()[:3000]
    product_type = (getattr(payload, "productType", None) or "").strip()[:40] or None
    style = (getattr(payload, "stylePreset", None) or "Minimal").strip()[:30]
    tone = (getattr(payload, "tone", None) or "confident").strip()[:40]
    goal = (getattr(payload, "goal", None) or "Performance optimization").strip()[:60]
    platform = (payload.platform or "Instagram").strip()[:40]

    if not product_name:
        product_name = "the same product as the reference creative"

    set_generation_progress(
        db, "optimizer_generation", progress_job_id, "building_prompt"
    )

    visual_prompt = f"""
You are the Lead Creative Director at a world-class advertising agency.

You are reviewing an existing advertisement that performed reasonably well.

Your task is to redesign it into a significantly stronger version while preserving the same product identity and campaign intent.

The result should feel like Version 2 of the same advertisement—not a completely different campaign.

==================================================
PRODUCT
==================================================

Brand:
{product_name}

Description:
{description}

Platform:
{platform}

Campaign Goal:
{goal}

Tone:
{tone}

Style:
{style}

==================================================
UPDATED COPY
==================================================

Headline:
{effective_headline if include_headline else "DISABLED — do not render a standard advertising headline"}

Primary Text:
{effective_primary_text if include_body else "DISABLED — do not render standard supporting body copy"}

CTA:
{effective_cta if include_cta else "DISABLED — do not render a standard CTA or CTA button"}

Creative Structure:
- Headline: {"enabled" if include_headline else "disabled"}
- Body Text: {"enabled" if include_body else "disabled"}
- CTA: {"enabled" if include_cta else "disabled"}
- Logo Mode: {logo_mode}

==================================================
PRIORITY ORDER
==================================================

When generating this optimized advertisement, follow these priorities in order:

1. Preserve the advertiser's core product, message, offer, and campaign objective.
   This should feel like an improved version of the same campaign, not a totally new campaign.

2. Maintain the Established Brand Identity.
   Use the Brand Kit to preserve branding, colors, typography, messaging, voice,
   personality, and design language.
   Only apply Brand Kit fields that are present.
   Never override the advertiser's branding.

3. Preserve the advertiser's selected creative structure.
   Disabled standard elements are intentional and must not be reintroduced.
   Explicitly requested in-scene text remains allowed even when standard ad copy is disabled.

4. Apply the optimization recommendations.
   Improve the creative using the optimizer's suggested copy, image prompt, and performance guidance,
   but do not sacrifice brand consistency, product accuracy, or selected structure.

5. Follow modern advertising and conversion best practices.
   Improve clarity, hierarchy, stopping power, trust, and commercial quality.

==================================================
OPTIMIZATION OBJECTIVES
==================================================

Apply these improvements:

{payload.improved_image_prompt}

==================================================
BRAND KIT
==================================================

{brand_kit_context}

Logo behavior:
{"Do not invent, generate, or render a standard logo, wordmark, monogram, or brand mark." if logo_mode == "none" else ("Create one simple, tasteful, original logo or wordmark based on the supplied brand/product name. Keep it secondary to the main creative and do not imitate a known trademark." if logo_mode == "generate" else "Use the supplied Brand Kit logo as the only standard logo. Preserve it accurately, keep it legible, and do not stretch, crop, recolor, or distort it.")}

==================================================
CREATIVE DIRECTION
==================================================

Improve the advertisement while keeping the same product identity.

The finished advertisement should be visually indistinguishable from a professionally designed digital advertisement created by a senior advertising designer using Adobe Photoshop.

Every design decision should reflect modern advertising best practices and commercial-quality graphic design.

Preserve the overall campaign theme.

Create a noticeably higher-quality version with:

• Better composition
• Better product placement
• Better lighting
• Better realism
• Better typography
• Better spacing
• Better hierarchy
• Better commercial appeal

==================================================
VISUAL HIERARCHY
==================================================

Priority:

1. Product or primary requested subject
2. Brand identity
3. {"Headline" if include_headline else "Explicitly requested scene content"}
4. {"Supporting text" if include_body else "Offer / supporting visual composition"}
5. Offer (if appropriate)
6. {"CTA" if include_cta else "Supporting visual composition"}

Do not reserve layout space for disabled standard ad elements.

The product or primary requested subject should dominate the composition.

Typography should support the subject—not compete with it.

==================================================
TYPOGRAPHY
==================================================

Use only correctly spelled English.

Use elegant professional marketing typography.

The text should be perfectly readable.

Avoid excessive wording.

Avoid clutter.

==================================================
QUALITY
==================================================

Create an advertisement that appears professionally designed.

Use:

• Studio-quality lighting
• Premium commercial photography
• Realistic shadows
• Natural reflections
• High-end textures
• Excellent depth of field
• Balanced composition

==================================================
NEGATIVE REQUIREMENTS
==================================================

Do NOT include:

Watermarks

Duplicate products

Random decorative objects

Unreadable typography

Misspelled words

Placeholder text

{"Any invented or fake logos" if logo_mode in {"none", "brand_kit"} else "Imitations of known trademarks or existing brand logos"}

Messy layouts

Cheap clip art

Distorted products

Think like an experienced performance marketing designer.

Every design decision should increase the likelihood that someone stops scrolling and takes action.

The advertisement should maximize visual attention while maintaining a premium brand appearance.

==================================================
FINAL GOAL
==================================================

The optimized advertisement should look like the result of an experienced creative team improving an already good campaign.

Someone should immediately think:

"This is a stronger version of the same advertisement."

Do not redesign the campaign from scratch.

Improve it.

""".strip()

    # Reserve image usage only after all request validation, Brand Kit
    # resolution, and optimized prompt construction have completed.
    if not admin:
        allowed_statuses = {"active", "trialing"}

        if status not in allowed_statuses and tier not in (None, "trial_monthly"):
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )

        require_pro_or_business(tier)

        cap_result = check_and_increment_usage(db, uid, tier)

        if not cap_result["allowed"]:
            create_usage_notifications(
                db,
                uid,
                resource="images",
                used=int(cap_result.get("used") or 0),
                cap=int(cap_result.get("cap") or 0),
                period_key=(cap_result.get("periodKey") or cap_result.get("month")),
                link="/account",
            )

            raise HTTPException(
                status_code=429,
                detail={
                    "message": "You’ve reached your monthly ad generation limit. Upgrade to continue.",
                    "used": cap_result["used"],
                    "cap": cap_result["cap"],
                    "month": cap_result["month"],
                    "upgradePath": "/account",
                },
            )

        image_usage_reservation = cap_result

        create_usage_notifications(
            db,
            uid,
            resource="images",
            used=int(cap_result.get("used") or 0),
            cap=int(cap_result.get("cap") or 0),
            period_key=(cap_result.get("periodKey") or cap_result.get("month")),
            link="/account",
        )

    else:
        cap_result = {
            "used": 0,
            "cap": 0,
            "month": None,
            "allowed": True,
        }

    try:
        reference_image_urls = _brand_kit_generation_references(
            brand_kit,
            product_name,
            (payload.creative_image_urls or [])[:3],
            use_brand_template=False,
        )

        set_generation_progress(
            db, "optimizer_generation", progress_job_id, "generating_creative"
        )
        img_bytes = await asyncio.to_thread(
            lambda: generate_gpt_image_bytes(
                prompt=visual_prompt,
                size=payload.imageSize or "1024x1024",
                input_image_url=(
                    brand_kit.get("logoUrl")
                    if logo_mode == "brand_kit"
                    else None
                ),
                input_image_urls=reference_image_urls,
            )
        )

        if not admin:
            ensure_storage_available(db, uid, tier, len(img_bytes))
        set_generation_progress(
            db, "optimizer_generation", progress_job_id, "uploading_creative"
        )
        image_asset = upload_png_to_firebase_storage(img_bytes, uid)
        register_storage_asset(
            db, uid, size_bytes=image_asset["fileSizeBytes"], asset_type="image"
        )
        image_url = image_asset["url"]

        set_generation_progress(
            db, "optimizer_generation", progress_job_id, "saving_library"
        )
        image_job_id = uuid.uuid4().hex
        try:
            db.collection("image_jobs").document(image_job_id).set(
                {
                    "uid": uid,
                    "createdAt": int(time.time()),
                    "status": "succeeded",
                    "source": "optimizer_generate",
                    "productName": product_name,
                    "description": description,
                    "tone": tone,
                    "goal": goal,
                    "stylePreset": style,
                    "productType": product_type,
                    "aspectRatio": aspect_ratio,
                    "referenceImageUrls": reference_image_urls,
                    "referenceImageCount": len(reference_image_urls),
                    "useBrandKit": payload.useBrandKit,
                    "brandKitUsed": bool(brand_kit_context),
                    "brandKitLogoUsed": bool(
                        logo_mode == "brand_kit" and brand_kit.get("logoUrl")
                    ),
                    "creativeElements": {
                        "headline": include_headline,
                        "body": include_body,
                        "cta": include_cta,
                        "logoMode": logo_mode,
                    },
                    "visualPrompt": visual_prompt,
                    "imageUrl": image_url,
                    "storagePath": image_asset.get("storagePath"),
                    "fileSizeBytes": image_asset.get("fileSizeBytes"),
                    "contentType": image_asset.get("contentType"),
                    "storageState": "active",
                    "copy": {
                        "headline": effective_headline,
                        "primary_text": effective_primary_text,
                        "cta": effective_cta,
                    },
                    "error": None,
                    "usage": {
                        "used": cap_result.get("used"),
                        "cap": cap_result.get("cap"),
                        "month": cap_result.get("month"),
                        "remaining": max(
                            0,
                            (cap_result.get("cap") or 0)
                            - (cap_result.get("used") or 0),
                        ),
                    },
                    "model": OPENAI_IMAGE_MODEL,
                }
            )
            track_event(
                db,
                uid,
                "creative.generated",
                event_id=f"image:{image_job_id}:generated",
                metadata={
                    "creativeId": image_job_id,
                    "creativeType": "image",
                    "source": "optimizer_generate",
                    "stylePreset": style,
                    "aspectRatio": aspect_ratio,
                    "usedBrandKit": bool(brand_kit_context),
                    "usedPerformanceIntelligence": False,
                    "creativeStructure": {
                        "headline": include_headline,
                        "body": include_body,
                        "cta": include_cta,
                        "logoMode": logo_mode,
                    },
                },
            )
        except Exception:
            pass

        return {
            "copy": {
                "headline": effective_headline,
                "primary_text": effective_primary_text,
                "cta": effective_cta,
            },
            "creativeElements": {
                "headline": include_headline,
                "body": include_body,
                "cta": include_cta,
                "logoMode": logo_mode,
            },
            "imageUrl": image_url,
            "imageJobId": image_job_id,
            "usage": {
                "used": cap_result.get("used"),
                "cap": cap_result.get("cap"),
                "month": cap_result.get("month"),
                "remaining": max(
                    0, (cap_result.get("cap") or 0) - (cap_result.get("used") or 0)
                ),
            },
        }

    except HTTPException:
        if not admin and image_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="images",
                reservation=image_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="generate_from_optimizer",
            )
        raise

    except Exception as exc:
        if not admin and image_usage_reservation:
            rollback_reserved_usage_with_logging(
                db=db,
                uid=uid,
                resource="images",
                reservation=image_usage_reservation,
                amount=1,
                job_id=progress_job_id,
                context="generate_from_optimizer",
            )

        print(
            "OPTIMIZER IMAGE GENERATION ERROR:",
            repr(exc),
            flush=True,
        )

        raise HTTPException(
            status_code=503,
            detail=public_image_generation_error(exc),
        ) from exc


# ---------------- Creation of Admin Page Routes ----------------


def _require_admin_request(authorization: str | None):
    """Return the authenticated admin UID and claims or raise 403."""
    admin_uid, _email, claims = require_user(authorization)

    if not is_admin(claims):
        raise HTTPException(status_code=403, detail="Admin only")

    return admin_uid, claims


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value if value is not None else default)
    except (TypeError, ValueError):
        return default


def _usage_percent(used: int, cap: int) -> int:
    if cap <= 0:
        return 0
    return max(0, round((used / cap) * 100))


def _firebase_timestamp_to_iso(value):
    if not value:
        return None

    try:
        if hasattr(value, "isoformat"):
            return value.isoformat()

        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    except Exception:
        return None

    return None


def _auth_timestamp_to_iso(milliseconds):
    try:
        if not milliseconds:
            return None

        return datetime.fromtimestamp(
            milliseconds / 1000,
            tz=timezone.utc,
        ).isoformat()
    except Exception:
        return None


def _get_admin_target_user(db, target_uid: str):
    """
    Return the Firestore reference and user document for an admin target.
    The Firebase Auth user must exist.
    """
    try:
        auth_user = admin_auth.get_user(target_uid)
    except Exception as exc:
        raise HTTPException(
            status_code=404,
            detail=f"User not found: {exc}",
        )

    user_ref = db.collection("users").document(target_uid)
    user_snapshot = user_ref.get()
    user_doc = user_snapshot.to_dict() or {}

    return auth_user, user_ref, user_doc


def _current_usage_period(db, target_uid: str):
    target_doc = db.collection("users").document(target_uid).get().to_dict() or {}

    return target_doc, get_usage_period(target_doc)


def _resource_admin_fields(resource: str) -> tuple[str, str, str]:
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
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported resource: {resource}",
        )

    return mapping[resource]


def _grant_bonus_capacity(
    *,
    db,
    target_uid: str,
    resource: str,
    credits: int,
):
    """
    Add bonus capacity for the target user's current billing period only.

    The bonus is stamped with a resource-specific period key. When that period
    ends, usage_caps.py automatically ignores and clears the expired bonus.
    """
    if credits <= 0:
        raise HTTPException(
            status_code=400,
            detail="Credits must be greater than zero.",
        )

    target_doc = (
        db.collection("users").document(target_uid).get().to_dict() or {}
    )

    usage_period = get_usage_period(target_doc)
    period_key = usage_period["periodKey"]

    used_field, bonus_field, bonus_period_field = _resource_admin_fields(
        resource
    )
    usage_ref = db.collection("usage").document(target_uid)

    @gc_firestore.transactional
    def _tx(transaction: gc_firestore.Transaction):
        snapshot = usage_ref.get(transaction=transaction)
        data = snapshot.to_dict() or {}

        current_period = data.get("periodKey") or data.get("month")

        if resource == "images":
            used = int(
                data.get(
                    used_field,
                    data.get("used", 0),
                )
                or 0
            )
        else:
            used = int(data.get(used_field, 0) or 0)

        saved_bonus = int(data.get(bonus_field, 0) or 0)
        saved_bonus_period = data.get(bonus_period_field)

        # New usage period: usage and prior bonuses start fresh.
        if current_period != period_key:
            used = 0
            saved_bonus = 0

        # A legacy or expired bonus must not be carried forward.
        if saved_bonus_period != period_key:
            saved_bonus = 0

        new_bonus = saved_bonus + credits

        update = {
            "periodKey": period_key,
            "periodStart": usage_period.get("periodStart"),
            "periodEnd": usage_period.get("periodEnd"),
            "periodSource": usage_period.get("periodSource"),
            "month": usage_period.get("month"),
            used_field: used,
            bonus_field: new_bonus,
            bonus_period_field: period_key,
            "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }

        # Preserve temporary backward compatibility for image usage.
        if resource == "images":
            update["used"] = used

        transaction.set(
            usage_ref,
            update,
            merge=True,
        )

        return {
            "ok": True,
            "uid": target_uid,
            "resource": resource,
            "used": used,
            "bonus": new_bonus,
            "granted": credits,
            "bonusPeriodKey": period_key,
            **usage_period,
        }

    return _tx(db.transaction())


def _reset_resource_usage(
    *,
    db,
    target_uid: str,
    resource: str,
    clear_bonus: bool = False,
):
    """
    Reset consumed usage to zero.

    A valid bonus is preserved only when its resource-specific bonus period key
    matches the active billing period. Expired and legacy bonuses are cleared
    automatically. Pass clear_bonus=True to remove a valid current-period bonus.
    """
    target_doc = (
        db.collection("users").document(target_uid).get().to_dict() or {}
    )

    usage_period = get_usage_period(target_doc)
    period_key = usage_period["periodKey"]

    used_field, bonus_field, bonus_period_field = _resource_admin_fields(
        resource
    )
    usage_ref = db.collection("usage").document(target_uid)

    @gc_firestore.transactional
    def _tx(transaction: gc_firestore.Transaction):
        snapshot = usage_ref.get(transaction=transaction)
        data = snapshot.to_dict() or {}

        saved_bonus = int(data.get(bonus_field, 0) or 0)
        saved_bonus_period = data.get(bonus_period_field)

        preserve_bonus = (
            not clear_bonus
            and saved_bonus > 0
            and saved_bonus_period == period_key
        )

        update = {
            "periodKey": period_key,
            "periodStart": usage_period.get("periodStart"),
            "periodEnd": usage_period.get("periodEnd"),
            "periodSource": usage_period.get("periodSource"),
            "month": usage_period.get("month"),
            used_field: 0,
            bonus_field: saved_bonus if preserve_bonus else 0,
            "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }

        if preserve_bonus:
            update[bonus_period_field] = period_key
        else:
            update[bonus_period_field] = gc_firestore.DELETE_FIELD

        if resource == "images":
            update["used"] = 0

        transaction.set(
            usage_ref,
            update,
            merge=True,
        )

        return {
            "ok": True,
            "uid": target_uid,
            "resource": resource,
            "used": 0,
            "bonus": saved_bonus if preserve_bonus else 0,
            "bonusCleared": not preserve_bonus,
            "bonusPreserved": preserve_bonus,
            **usage_period,
        }

    return _tx(db.transaction())



# ---------------- Generation Feedback ----------------
class GenerationFeedbackBody(BaseModel):
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    comment: Optional[str] = Field(default=None, max_length=1000)
    skipped: bool = False



@app.get("/feedback/{resource_type}/{resource_id}")
def get_generation_feedback(
    resource_type: str,
    resource_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()

    resource = (resource_type or "").strip().lower()
    collections = {
        "image": "image_jobs",
        "video": "video_jobs",
        "optimizer": "optimizer_jobs",
    }
    collection = collections.get(resource)

    if not collection:
        raise HTTPException(status_code=400, detail="Invalid feedback resource type.")
    if not resource_id:
        raise HTTPException(status_code=400, detail="Resource ID is required.")

    ref = db.collection(collection).document(resource_id)
    snap = ref.get()

    if not snap.exists:
        raise HTTPException(status_code=404, detail="Result not found.")

    data = snap.to_dict() or {}

    if resource == "optimizer" and data.get("jobType") != "optimizer":
        raise HTTPException(
            status_code=400,
            detail="Feedback is only available for completed optimizer analyses.",
        )

    if not is_admin(claims) and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    feedback = data.get("feedback")
    return {
        "ok": True,
        "feedback": feedback if isinstance(feedback, dict) else None,
    }


@app.post("/feedback/{resource_type}/{resource_id}")
def save_generation_feedback(
    resource_type: str,
    resource_id: str,
    payload: GenerationFeedbackBody,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()

    resource = (resource_type or "").strip().lower()
    collections = {
        "image": "image_jobs",
        "video": "video_jobs",
        "optimizer": "optimizer_jobs",
    }
    collection = collections.get(resource)
    if not collection:
        raise HTTPException(status_code=400, detail="Invalid feedback resource type.")
    if not resource_id:
        raise HTTPException(status_code=400, detail="Resource ID is required.")
    if not payload.skipped and payload.rating is None:
        raise HTTPException(status_code=400, detail="A rating is required unless feedback is skipped.")

    ref = db.collection(collection).document(resource_id)
    snap = ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Result not found.")
    data = snap.to_dict() or {}
    if resource == "optimizer" and data.get("jobType") != "optimizer":
        raise HTTPException(status_code=400, detail="Feedback is only available for completed optimizer analyses.")
    if not is_admin(claims) and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    feedback = {
        "rating": None if payload.skipped else payload.rating,
        "comment": None if payload.skipped else ((payload.comment or "").strip() or None),
        "skipped": bool(payload.skipped),
        "uid": uid,
        "updatedAt": int(time.time()),
    }
    if not isinstance(data.get("feedback"), dict):
        feedback["createdAt"] = int(time.time())
    else:
        feedback["createdAt"] = data.get("feedback", {}).get("createdAt") or int(time.time())

    ref.set({"feedback": feedback}, merge=True)
    return {"ok": True, "feedback": feedback}



# ---------------- Retention Feedback ----------------
RETENTION_FEEDBACK_REASONS = {
    "no_need": "Haven't needed another ad yet",
    "results": "Results weren't what I needed",
    "complexity": "Too complicated",
    "missing_feature": "Couldn't find the feature I needed",
    "pricing": "Plans/pricing didn't work for me",
    "other": "Something else",
}


class RetentionFeedbackBody(BaseModel):
    token: str = Field(min_length=32, max_length=160)
    reason: Optional[str] = Field(default=None, max_length=40)
    comment: Optional[str] = Field(default=None, max_length=2000)


def _retention_feedback_user_snapshot(db, uid: str) -> dict:
    profile = db.collection("users").document(uid).get().to_dict() or {}
    stripe_obj = profile.get("stripe") or {}

    display_name = (
        str(profile.get("fullName") or "").strip()
        or " ".join(
            str(value).strip()
            for value in (profile.get("firstName"), profile.get("lastName"))
            if value
        ).strip()
        or str(profile.get("displayName") or "").strip()
    )

    email = str(profile.get("email") or "").strip()
    try:
        auth_user = admin_auth.get_user(uid)
        display_name = display_name or str(auth_user.display_name or "").strip()
        email = email or str(auth_user.email or "").strip()
    except Exception:
        pass

    tier_value, helper_status = get_tier_and_status(profile)
    return {
        "displayName": display_name or "ADGen user",
        "email": email,
        "tier": stripe_obj.get("tier") or profile.get("tier") or tier_value or "unknown",
        "status": stripe_obj.get("status") or profile.get("subscriptionStatus") or helper_status or "inactive",
    }


@app.post("/feedback/retention")
def save_retention_feedback(payload: RetentionFeedbackBody):
    """
    Record the answer selected from the one-time retention feedback email.

    The email URL contains only a random opaque invite token. No authentication,
    email address, or user ID is exposed in the link.
    """
    db = get_db()
    token = str(payload.token or "").strip()
    invite_ref = db.collection("retention_feedback_invites").document(token)
    invite_snap = invite_ref.get()

    if not invite_snap.exists:
        raise HTTPException(status_code=404, detail="This feedback link is not valid.")

    invite = invite_snap.to_dict() or {}
    uid = str(invite.get("uid") or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="This feedback link is incomplete.")

    now = int(time.time())
    expires_at = _safe_int(invite.get("expiresAt"), 0)
    if expires_at and now > expires_at:
        raise HTTPException(status_code=410, detail="This feedback link has expired.")

    reason = str(payload.reason or "").strip().lower()
    comment = str(payload.comment or "").strip()

    feedback_ref = db.collection("retention_feedback").document(uid)
    existing_snap = feedback_ref.get()
    existing = existing_snap.to_dict() or {}

    if reason and reason not in RETENTION_FEEDBACK_REASONS:
        raise HTTPException(status_code=400, detail="Invalid feedback option.")

    if not reason and not comment:
        raise HTTPException(status_code=400, detail="Choose an option or leave a comment.")

    if not reason:
        reason = str(existing.get("reason") or "").strip().lower()
        if not reason:
            raise HTTPException(status_code=400, detail="Choose a feedback option first.")

    user = _retention_feedback_user_snapshot(db, uid)
    created_at = _safe_int(existing.get("createdAt"), now) if existing else now

    record = {
        "uid": uid,
        "email": user.get("email") or invite.get("recipient") or "",
        "displayName": user.get("displayName") or "ADGen user",
        "tier": str(user.get("tier") or "unknown"),
        "status": str(user.get("status") or "inactive"),
        "feedbackType": "retention",
        "source": "inactive_generation_email",
        "campaign": "retention_feedback_7d",
        "reason": reason,
        "reasonLabel": RETENTION_FEEDBACK_REASONS[reason],
        "comment": comment if payload.comment is not None else existing.get("comment"),
        "createdAt": created_at,
        "updatedAt": now,
        "inviteCreatedAt": _safe_int(invite.get("createdAt"), 0) or None,
    }

    feedback_ref.set(record, merge=True)
    invite_ref.set(
        {
            "status": "responded",
            "selectedReason": reason,
            "respondedAt": now,
            "updatedAt": now,
        },
        merge=True,
    )

    try:
        track_event(
            db,
            uid,
            "feedback.retention_submitted",
            event_id=f"retention_feedback:{uid}",
            metadata={
                "reason": reason,
                "hasComment": bool(record.get("comment")),
                "campaign": "retention_feedback_7d",
            },
            source="email_engine",
        )
    except Exception as exc:
        print("RETENTION FEEDBACK EVENT ERROR:", repr(exc), flush=True)

    return {
        "ok": True,
        "reason": reason,
        "reasonLabel": RETENTION_FEEDBACK_REASONS[reason],
        "comment": record.get("comment") or "",
    }


@app.get("/admin/feedback")
def admin_list_feedback(
    authorization: str | None = Header(default=None),
    reason: str = Query(default="all"),
    q: str = Query(default=""),
    days: int = Query(default=0, ge=0, le=3650),
    limit: int = Query(default=250, ge=1, le=500),
) -> dict[str, Any]:
    """Return retention feedback responses and an aggregate reason breakdown."""
    _require_admin_request(authorization)
    db = get_db()

    reason_norm = str(reason or "all").strip().lower()
    q_norm = str(q or "").strip().lower()
    if reason_norm != "all" and reason_norm not in RETENTION_FEEDBACK_REASONS:
        raise HTTPException(status_code=400, detail="Invalid feedback reason.")

    cutoff = int(time.time()) - days * 86400 if days else 0
    rows = []

    try:
        query_ref = db.collection("retention_feedback").order_by(
            "updatedAt", direction=gc_firestore.Query.DESCENDING
        ).limit(500)
        snapshots = list(query_ref.stream())
    except Exception:
        # Older/just-created collections can still be read safely without ordering.
        snapshots = list(db.collection("retention_feedback").limit(500).stream())

    for snap in snapshots:
        data = snap.to_dict() or {}
        updated_at = _safe_int(data.get("updatedAt"), 0)
        if cutoff and updated_at < cutoff:
            continue
        if reason_norm != "all" and str(data.get("reason") or "").lower() != reason_norm:
            continue
        if q_norm:
            haystack = " ".join(
                str(value or "")
                for value in (
                    data.get("displayName"),
                    data.get("email"),
                    data.get("uid"),
                    data.get("reasonLabel"),
                    data.get("comment"),
                    data.get("tier"),
                )
            ).lower()
            if q_norm not in haystack:
                continue
        rows.append({"id": snap.id, **data})
        if len(rows) >= limit:
            break

    # Summary intentionally uses all retention responses, independent of the
    # current table filter, so the admin always sees the true distribution.
    summary_counts = {key: 0 for key in RETENTION_FEEDBACK_REASONS}
    total_responses = 0
    comments = 0
    try:
        all_snaps = db.collection("retention_feedback").limit(1000).stream()
        for snap in all_snaps:
            data = snap.to_dict() or {}
            response_reason = str(data.get("reason") or "").lower()
            if response_reason in summary_counts:
                summary_counts[response_reason] += 1
                total_responses += 1
            if str(data.get("comment") or "").strip():
                comments += 1
    except Exception:
        pass

    breakdown = [
        {
            "reason": key,
            "label": label,
            "count": summary_counts[key],
            "percent": round((summary_counts[key] / total_responses) * 100) if total_responses else 0,
        }
        for key, label in RETENTION_FEEDBACK_REASONS.items()
    ]

    return {
        "items": rows,
        "count": len(rows),
        "summary": {
            "totalResponses": total_responses,
            "withComments": comments,
            "breakdown": breakdown,
        },
        "filters": {"reason": reason_norm, "q": q or "", "days": days},
    }


# ---------------- Admin Creative Manager ----------------
def _admin_creative_user(db, uid: str, cache: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not uid:
        return {
            "uid": "",
            "email": "",
            "displayName": "Unknown user",
            "tier": "unknown",
            "status": "inactive",
        }

    if uid in cache:
        return cache[uid]

    profile = {}
    try:
        snap = db.collection("users").document(uid).get()
        profile = snap.to_dict() or {} if snap.exists else {}
    except Exception:
        profile = {}

    auth_user = None
    try:
        auth_user = admin_auth.get_user(uid)
    except Exception:
        auth_user = None

    stripe_obj = profile.get("stripe") or {}
    display_name = (
        (profile.get("fullName") or "").strip()
        or " ".join(
            str(value).strip()
            for value in [profile.get("firstName"), profile.get("lastName")]
            if value
        ).strip()
        or ((getattr(auth_user, "display_name", None) or "").strip())
        or "AdGen user"
    )

    email = (
        (profile.get("email") or "").strip()
        or ((getattr(auth_user, "email", None) or "").strip())
    )

    tier_value, helper_status = get_tier_and_status(profile)
    tier = stripe_obj.get("tier") or profile.get("tier") or tier_value or "unknown"
    subscription_status = (
        stripe_obj.get("status")
        or profile.get("subscriptionStatus")
        or helper_status
        or "inactive"
    )

    result = {
        "uid": uid,
        "email": email,
        "displayName": display_name,
        "tier": str(tier),
        "status": str(subscription_status).lower(),
    }
    cache[uid] = result
    return result


def _admin_creative_item(kind: str, doc_id: str, data: dict, user: dict) -> dict:
    is_video = kind == "video"
    is_optimizer = kind == "optimizer"
    optimizer_result = data.get("result") if isinstance(data.get("result"), dict) else {}
    media_url = (
        _pick(data, ["finalVideoUrl", "videoUrl", "outputUrl"], default=None)
        if is_video
        else (None if is_optimizer else _pick(data, ["imageUrl"], default=None))
    )
    thumbnail_url = (
        _pick(data, ["thumbnailUrl", "posterUrl"], default=None)
        if is_video
        else media_url
    )

    brief = data.get("brief") if isinstance(data.get("brief"), dict) else {}
    audio = data.get("audio") if isinstance(data.get("audio"), dict) else {}
    storyboard = data.get("storyboard") if isinstance(data.get("storyboard"), dict) else {}
    scenes = storyboard.get("scenes") if isinstance(storyboard.get("scenes"), list) else []
    if not scenes and isinstance(data.get("scenes"), list):
        scenes = data.get("scenes") or []

    if is_video:
        # Prefer the user's own creative direction. Compiled/provider prompts are
        # available separately for admin diagnostics and are not substituted for
        # the user's request.
        prompt = _pick(
            data,
            ["userGenerationPrompt", "userPrompt", "promptText", "description", "directorPrompt"],
            default="",
        )
        if not prompt:
            prompt = _pick(
                brief,
                ["creativeDirection", "description"],
                default="",
            )
    elif is_optimizer:
        prompt = _pick(optimizer_result, ["summary", "diagnosis"], default="")
    else:
        prompt = _pick(data, ["visualPrompt", "prompt"], default="")

    video_generation = None
    if is_video:
        voice_mode = _pick(audio, ["voiceMode"], default=None) or _pick(
            brief, ["voiceMode"], default=None
        )
        video_generation = {
            "mode": data.get("kind") or None,
            "companyName": data.get("companyName") or None,
            "productName": _pick(data, ["productName", "product_name"], default=None)
                or _pick(brief, ["subjectName"], default=None),
            "description": data.get("description") or brief.get("description") or None,
            "creativeDirection": brief.get("creativeDirection") or data.get("fullCreativeDirection") or None,
            "offer": brief.get("offer") or None,
            "audience": brief.get("audience") or None,
            "tone": brief.get("tone") or None,
            "platform": brief.get("platform") or None,
            "voiceMode": voice_mode,
            "voiceoverScript": data.get("voiceoverScript") or brief.get("voiceoverScript") or None,
            "soundEffects": (
                audio.get("soundEffects")
                if "soundEffects" in audio
                else brief.get("soundEffects")
            ),
            "backgroundMusic": (
                audio.get("backgroundMusic")
                if "backgroundMusic" in audio
                else brief.get("backgroundMusic")
            ),
            "captions": brief.get("captions") if "captions" in brief else None,
            "ctaFinish": (
                data.get("ctaFinish")
                if "ctaFinish" in data
                else brief.get("endCard")
            ),
            "callToAction": data.get("callToAction") or brief.get("cta") or None,
            "textOverlays": (
                data.get("textOverlays")
                if "textOverlays" in data
                else brief.get("textOverlays")
            ),
            "storyboardSceneCount": len(scenes),
            "storyboard": storyboard or None,
            "compiledPrompt": _pick(
                data,
                ["compiledGenerationPrompt", "compiledPrompt", "directorPrompt"],
                default=None,
            ),
            "compiledKlingPrompt": data.get("compiledKlingPrompt") or None,
            "compiledKlingPayload": (
                data.get("compiledKlingPayload")
                if isinstance(data.get("compiledKlingPayload"), dict)
                else None
            ),
            "finalTextPlan": (
                data.get("finalTextPlan")
                if isinstance(data.get("finalTextPlan"), dict)
                else None
            ),
        }

    return {
        "id": doc_id,
        "kind": kind,
        "uid": data.get("uid") or "",
        "createdAt": _safe_int(data.get("createdAt"), 0),
        "updatedAt": _safe_int(data.get("updatedAt"), 0),
        "status": str(data.get("status") or "unknown").lower(),
        "source": data.get("source") or data.get("sourceType") or None,
        "productName": _pick(data, ["productName", "product_name"], default=None)
            or (_pick(brief, ["subjectName"], default=None) if is_video else None),
        "url": media_url,
        "thumbnailUrl": thumbnail_url,
        "prompt": prompt or "",
        "copy": data.get("copy") if isinstance(data.get("copy"), dict) else None,
        "ratio": _pick(data, ["aspectRatio", "ratio"], default=None),
        "duration": _safe_int(data.get("duration"), 0) if is_video else None,
        "feedback": data.get("feedback") if isinstance(data.get("feedback"), dict) else None,
        "optimizerResult": optimizer_result if is_optimizer else None,
        "videoGeneration": video_generation,
        "model": data.get("model") or data.get("provider") or None,
        "fileSizeBytes": _safe_int(data.get("fileSizeBytes"), 0),
        "error": data.get("error") or None,
        "brandKitUsed": bool(data.get("brandKitUsed") or data.get("useBrandKit") or brief.get("useBrandKit")),
        "creativeElements": (
            data.get("creativeElements")
            if isinstance(data.get("creativeElements"), dict)
            else None
        ),
        "structureSource": (
            (data.get("creativeElements") or {}).get("source")
            if isinstance(data.get("creativeElements"), dict)
            else None
        ),
        "user": user,
    }

@app.get("/admin/creative")
def admin_list_creative(
    authorization: str | None = Header(default=None),
    kind: str = Query(default="all"),
    status: str = Query(default="all"),
    q: str = Query(default=""),
    days: int = Query(default=0, ge=0, le=3650),
    limit: int = Query(default=48, ge=1, le=100),
    cursor: int | None = Query(default=None),
) -> dict[str, Any]:
    """Return a read-only, admin-only view of generated images, videos, and optimizer runs."""
    _require_admin_request(authorization)
    db = get_db()

    kind_norm = (kind or "all").strip().lower()
    status_norm = (status or "all").strip().lower()
    search_norm = (q or "").strip().lower()

    if kind_norm not in {"all", "image", "video", "optimizer"}:
        raise HTTPException(status_code=400, detail="Invalid creative type.")

    collections = []
    if kind_norm in {"all", "image"}:
        collections.append(("image", "image_jobs"))
    if kind_norm in {"all", "video"}:
        collections.append(("video", "video_jobs"))
    if kind_norm in {"all", "optimizer"}:
        collections.append(("optimizer", "optimizer_jobs"))

    start_timestamp = 0
    if days > 0:
        start_timestamp = int(time.time()) - (days * 86400)

    # Fetch enough records to support cross-collection merge and light admin search.
    per_collection_limit = min(300, max(limit * 3, 100 if search_norm else limit * 2))
    raw_items: list[tuple[str, str, dict]] = []

    for creative_kind, collection_name in collections:
        query_ref = db.collection(collection_name).order_by(
            "createdAt", direction=gc_firestore.Query.DESCENDING
        )

        if cursor is not None:
            query_ref = query_ref.where("createdAt", "<", int(cursor))
        if start_timestamp:
            query_ref = query_ref.where("createdAt", ">=", start_timestamp)

        query_ref = query_ref.limit(per_collection_limit)

        try:
            for snap in query_ref.stream():
                data = snap.to_dict() or {}
                if creative_kind == "optimizer" and data.get("jobType") != "optimizer":
                    continue
                item_status = str(data.get("status") or "unknown").lower()
                if status_norm != "all" and item_status != status_norm:
                    continue
                raw_items.append((creative_kind, snap.id, data))
        except Exception as exc:
            print(
                f"ADMIN CREATIVE QUERY ERROR collection={collection_name}:",
                repr(exc),
                flush=True,
            )
            raise HTTPException(
                status_code=500,
                detail=f"Could not load {creative_kind} creative records.",
            )

    raw_items.sort(
        key=lambda row: (_safe_int(row[2].get("createdAt"), 0), row[1]),
        reverse=True,
    )

    user_cache: dict[str, dict[str, Any]] = {}
    items = []

    for creative_kind, doc_id, data in raw_items:
        uid = str(data.get("uid") or "")
        user = _admin_creative_user(db, uid, user_cache)
        item = _admin_creative_item(creative_kind, doc_id, data, user)

        if search_norm:
            copy_obj = item.get("copy") or {}
            haystack = " ".join(
                str(value or "")
                for value in [
                    item.get("id"),
                    item.get("uid"),
                    item.get("kind"),
                    item.get("status"),
                    item.get("productName"),
                    item.get("prompt"),
                    (item.get("videoGeneration") or {}).get("description"),
                    (item.get("videoGeneration") or {}).get("creativeDirection"),
                    (item.get("videoGeneration") or {}).get("callToAction"),
                    (item.get("videoGeneration") or {}).get("voiceoverScript"),
                    item.get("model"),
                    item.get("source"),
                    user.get("email"),
                    user.get("displayName"),
                    copy_obj.get("headline"),
                    copy_obj.get("primary_text"),
                    copy_obj.get("cta"),
                    (item.get("feedback") or {}).get("comment"),
                    (item.get("feedback") or {}).get("rating"),
                ]
            ).lower()
            if search_norm not in haystack:
                continue

        items.append(item)
        if len(items) >= limit:
            break

    next_cursor = None
    if len(items) == limit:
        last_created_at = _safe_int(items[-1].get("createdAt"), 0)
        if last_created_at > 0:
            next_cursor = last_created_at

    return {
        "items": items,
        "nextCursor": next_cursor,
        "count": len(items),
        "filters": {
            "kind": kind_norm,
            "status": status_norm,
            "q": q or "",
            "days": days,
        },
    }


@app.get("/admin/users")
def admin_list_users(
    authorization: str | None = Header(default=None),
    q: str = Query(default=""),
    tier: str = Query(default="all"),
    status: str = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=200),
    page_token: str = Query(default=""),
) -> dict[str, Any]:
    try:
        _require_admin_request(authorization)

        db = get_db()

        q_norm = (q or "").strip().lower()
        tier_norm = (tier or "all").strip().lower()
        status_norm = (status or "all").strip().lower()

        page = admin_auth.list_users(
            page_token=page_token or None,
            max_results=limit,
        )

        results = []

        for auth_user in page.users:
            auth_uid = auth_user.uid
            auth_email = auth_user.email or ""
            display_name = (auth_user.display_name or "").strip()

            created_iso = _auth_timestamp_to_iso(
                getattr(
                    auth_user.user_metadata,
                    "creation_timestamp",
                    None,
                )
            )

            last_sign_in_iso = _auth_timestamp_to_iso(
                getattr(
                    auth_user.user_metadata,
                    "last_sign_in_timestamp",
                    None,
                )
            )

            profile = {}

            try:
                snapshot = db.collection("users").document(auth_uid).get()
                if snapshot.exists:
                    profile = snapshot.to_dict() or {}
            except Exception:
                profile = {}

            first_name = (profile.get("firstName") or "").strip()
            last_name = (profile.get("lastName") or "").strip()

            if not first_name and not last_name and display_name:
                name_parts = display_name.split()

                if len(name_parts) >= 2:
                    first_name = name_parts[0]
                    last_name = " ".join(name_parts[1:])
                else:
                    first_name = display_name

            full_name = f"{first_name} {last_name}".strip()

            tier_for_caps, helper_status = get_tier_and_status(profile)
            stripe_object = profile.get("stripe") or {}

            requested_tier = (stripe_object.get("requestedTier") or "").strip()

            user_tier = stripe_object.get("tier") or profile.get("tier") or "-"
            user_tier = str(user_tier).strip() or "-"

            stripe_status = stripe_object.get("status") or helper_status or "inactive"
            stripe_status = str(stripe_status).strip().lower()

            customer_id = (stripe_object.get("customerId") or "").strip()

            subscription_id = (stripe_object.get("subscriptionId") or "").strip()

            price_id = (stripe_object.get("priceId") or "").strip()

            period_start = (
                _safe_int(
                    stripe_object.get("currentPeriodStart"),
                    0,
                )
                or None
            )

            period_end = (
                _safe_int(
                    stripe_object.get("currentPeriodEnd"),
                    0,
                )
                or None
            )

            requested_tier_at = _firebase_timestamp_to_iso(
                stripe_object.get("requestedTierAt")
            )

            image_usage = peek_usage(
                db,
                auth_uid,
                tier_for_caps,
                profile,
            )
            image_used = _safe_int(image_usage.get("used"))
            image_cap = _safe_int(image_usage.get("cap"))
            image_remaining = _safe_int(
                image_usage.get("remaining"),
                max(0, image_cap - image_used),
            )
            image_usage_pct = _usage_percent(
                image_used,
                image_cap,
            )

            video_usage = peek_resource(
                db,
                auth_uid,
                tier_for_caps,
                "video_credits",
                profile,
            )
            video_used = _safe_int(video_usage.get("used"))
            video_cap = _safe_int(video_usage.get("cap"))
            video_remaining = _safe_int(
                video_usage.get("remaining"),
                max(0, video_cap - video_used),
            )
            video_usage_pct = _usage_percent(
                video_used,
                video_cap,
            )

            optimizer_usage = peek_resource(
                db,
                auth_uid,
                tier_for_caps,
                "optimizer_runs",
                profile,
            )
            optimizer_used = _safe_int(optimizer_usage.get("used"))
            optimizer_cap = _safe_int(optimizer_usage.get("cap"))
            optimizer_remaining = _safe_int(
                optimizer_usage.get("remaining"),
                max(0, optimizer_cap - optimizer_used),
            )
            optimizer_usage_pct = _usage_percent(
                optimizer_used,
                optimizer_cap,
            )

            storage_summary = {}

            try:
                storage_summary = (
                    get_storage_summary(
                        db,
                        auth_uid,
                        tier_for_caps,
                    )
                    or {}
                )
            except Exception:
                storage_summary = {}

            storage_used_bytes = _safe_int(
                storage_summary.get("usedBytes") or storage_summary.get("used_bytes")
            )
            storage_limit_bytes = _safe_int(
                storage_summary.get("limitBytes") or storage_summary.get("limit_bytes")
            )
            storage_asset_count = _safe_int(
                storage_summary.get("assetCount") or storage_summary.get("asset_count")
            )

            storage_usage_pct = _safe_int(
                storage_summary.get("usagePct") or storage_summary.get("usage_pct")
            )

            if storage_usage_pct <= 0 and storage_limit_bytes > 0:
                storage_usage_pct = _usage_percent(
                    storage_used_bytes,
                    storage_limit_bytes,
                )

            if tier_norm != "all" and user_tier.lower() != tier_norm:
                continue

            if status_norm != "all" and stripe_status.lower() != status_norm:
                continue

            if q_norm:
                search_text = " ".join(
                    [
                        first_name,
                        last_name,
                        full_name,
                        display_name,
                        auth_email,
                        auth_uid,
                        customer_id,
                    ]
                ).lower()

                if q_norm not in search_text:
                    continue

            results.append(
                {
                    "uid": auth_uid,
                    "firstName": first_name,
                    "lastName": last_name,
                    "fullName": full_name or display_name or "-",
                    "displayName": display_name,
                    "email": auth_email,
                    "emailVerified": bool(auth_user.email_verified),
                    "disabled": bool(auth_user.disabled),
                    "createdAt": created_iso,
                    "lastSignInAt": last_sign_in_iso,
                    "tier": user_tier,
                    "requestedTier": requested_tier,
                    "requestedTierAt": requested_tier_at,
                    "stripeStatus": stripe_status,
                    "customerId": customer_id,
                    "subscriptionId": subscription_id,
                    "priceId": price_id,
                    "currentPeriodStart": period_start,
                    "currentPeriodEnd": period_end,
                    "used": image_used,
                    "cap": image_cap,
                    "remaining": image_remaining,
                    "usagePct": image_usage_pct,
                    "monthlyUsage": image_used,
                    "videoUsed": video_used,
                    "videoCap": video_cap,
                    "videoRemaining": video_remaining,
                    "videoUsagePct": video_usage_pct,
                    "optimizerUsed": optimizer_used,
                    "optimizerCap": optimizer_cap,
                    "optimizerRemaining": optimizer_remaining,
                    "optimizerUsagePct": optimizer_usage_pct,
                    "storageUsedBytes": storage_used_bytes,
                    "storageLimitBytes": storage_limit_bytes,
                    "storageAssetCount": storage_asset_count,
                    "storageUsagePct": storage_usage_pct,
                    "hasProfile": bool(profile),
                    "periodKey": image_usage.get("periodKey"),
                    "periodStart": image_usage.get("periodStart"),
                    "periodEnd": image_usage.get("periodEnd"),
                    "periodSource": image_usage.get("periodSource"),
                }
            )

        return {
            "users": results,
            "nextCursor": page.next_page_token or "",
            "returned": len(results),
        }

    except HTTPException:
        raise

    except Exception as exc:
        print("ADMIN USERS ERROR:", repr(exc))
        traceback.print_exc()

        return JSONResponse(
            status_code=500,
            content={"detail": str(exc)},
        )


# ---------- Image usage ----------


@app.post("/admin/users/{target_uid}/usage/grant")
def admin_grant_image_credits(
    target_uid: str,
    authorization: str | None = Header(default=None),
    credits: int = Query(default=5, ge=1, le=1000),
):
    _require_admin_request(authorization)

    result = _grant_bonus_capacity(
        db=get_db(),
        target_uid=target_uid,
        resource="images",
        credits=credits,
    )

    return {
        **result,
        "bonusImageCredits": result["bonus"],
        "bonusImageCreditsPeriodKey": result["bonusPeriodKey"],
    }


@app.post("/admin/users/{target_uid}/usage/reset")
def admin_reset_image_usage(
    target_uid: str,
    authorization: str | None = Header(default=None),
    clear_bonus: bool = Query(default=False),
):
    _require_admin_request(authorization)

    result = _reset_resource_usage(
        db=get_db(),
        target_uid=target_uid,
        resource="images",
        clear_bonus=clear_bonus,
    )

    return {
        **result,
        "imageUsed": 0,
        "used": 0,
        "bonusImageCredits": result["bonus"],
    }


# ---------- Video usage ----------


@app.post("/admin/users/{target_uid}/video/usage/grant")
def admin_grant_video_credits(
    target_uid: str,
    authorization: str | None = Header(default=None),
    credits: int = Query(default=1, ge=1, le=250),
):
    _require_admin_request(authorization)

    result = _grant_bonus_capacity(
        db=get_db(),
        target_uid=target_uid,
        resource="video_credits",
        credits=credits,
    )

    return {
        **result,
        "bonusVideoCredits": result["bonus"],
        "bonusVideoCreditsPeriodKey": result["bonusPeriodKey"],
        "videoCreditsUsed": result["used"],
        "video_used": result["used"],
    }


@app.post("/admin/users/{target_uid}/video/usage/reset")
def admin_reset_video_usage(
    target_uid: str,
    authorization: str | None = Header(default=None),
    clear_bonus: bool = Query(default=False),
):
    _require_admin_request(authorization)

    result = _reset_resource_usage(
        db=get_db(),
        target_uid=target_uid,
        resource="video_credits",
        clear_bonus=clear_bonus,
    )

    return {
        **result,
        "bonusVideoCredits": result["bonus"],
        "videoCreditsUsed": 0,
        "video_used": 0,
    }


# ---------- Optimizer usage ----------


@app.post("/admin/users/{target_uid}/optimizer/usage/grant")
def admin_grant_optimizer_runs(
    target_uid: str,
    authorization: str | None = Header(default=None),
    credits: int = Query(default=5, ge=1, le=500),
):
    _require_admin_request(authorization)

    result = _grant_bonus_capacity(
        db=get_db(),
        target_uid=target_uid,
        resource="optimizer_runs",
        credits=credits,
    )

    return {
        **result,
        "bonusOptimizerRuns": result["bonus"],
        "bonusOptimizerRunsPeriodKey": result["bonusPeriodKey"],
        "optimizerRunsUsed": result["used"],
    }


@app.post("/admin/users/{target_uid}/optimizer/usage/reset")
def admin_reset_optimizer_usage(
    target_uid: str,
    authorization: str | None = Header(default=None),
    clear_bonus: bool = Query(default=False),
):
    _require_admin_request(authorization)

    result = _reset_resource_usage(
        db=get_db(),
        target_uid=target_uid,
        resource="optimizer_runs",
        clear_bonus=clear_bonus,
    )

    return {
        **result,
        "bonusOptimizerRuns": result["bonus"],
        "optimizerRunsUsed": 0,
    }


@app.post("/admin/users/{target_uid}/usage/reset-all")
def admin_reset_all_usage(
    target_uid: str,
    authorization: str | None = Header(default=None),
    clear_bonus: bool = Query(default=False),
):
    _require_admin_request(authorization)

    db = get_db()

    target_doc = (
        db.collection("users").document(target_uid).get().to_dict() or {}
    )

    usage_period = get_usage_period(target_doc)
    period_key = usage_period["periodKey"]
    usage_ref = db.collection("usage").document(target_uid)

    @gc_firestore.transactional
    def _tx(transaction: gc_firestore.Transaction):
        snapshot = usage_ref.get(transaction=transaction)
        data = snapshot.to_dict() or {}

        update = {
            "periodKey": period_key,
            "periodStart": usage_period.get("periodStart"),
            "periodEnd": usage_period.get("periodEnd"),
            "periodSource": usage_period.get("periodSource"),
            "month": usage_period.get("month"),
            "imageUsed": 0,
            "used": 0,
            "videoCreditsUsed": 0,
            "optimizerRunsUsed": 0,
            "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }

        bonus_configs = [
            (
                "bonusImageCredits",
                "bonusImageCreditsPeriodKey",
            ),
            (
                "bonusVideoCredits",
                "bonusVideoCreditsPeriodKey",
            ),
            (
                "bonusOptimizerRuns",
                "bonusOptimizerRunsPeriodKey",
            ),
        ]

        preserved_bonuses = {}

        for bonus_field, bonus_period_field in bonus_configs:
            saved_bonus = int(data.get(bonus_field, 0) or 0)
            saved_bonus_period = data.get(bonus_period_field)

            preserve_bonus = (
                not clear_bonus
                and saved_bonus > 0
                and saved_bonus_period == period_key
            )

            update[bonus_field] = saved_bonus if preserve_bonus else 0

            if preserve_bonus:
                update[bonus_period_field] = period_key
            else:
                update[bonus_period_field] = gc_firestore.DELETE_FIELD

            preserved_bonuses[bonus_field] = (
                saved_bonus if preserve_bonus else 0
            )

        transaction.set(
            usage_ref,
            update,
            merge=True,
        )

        return preserved_bonuses

    preserved = _tx(db.transaction())

    return {
        "ok": True,
        "uid": target_uid,
        "imagesUsed": 0,
        "videoCreditsUsed": 0,
        "optimizerRunsUsed": 0,
        "bonusImageCredits": preserved["bonusImageCredits"],
        "bonusVideoCredits": preserved["bonusVideoCredits"],
        "bonusOptimizerRuns": preserved["bonusOptimizerRuns"],
        "bonusCleared": bool(clear_bonus),
        **usage_period,
    }


# ---------- Requested plan changes ----------


@app.post("/admin/users/{target_uid}/tier/request")
def admin_request_tier_change(
    target_uid: str,
    body: AdminRequestTierBody,
    authorization: str | None = Header(default=None),
):
    _require_admin_request(authorization)

    requested_tier = (body.requestedTier or "").strip()

    allowed_tiers = {
        "trial_monthly",
        "starter_monthly",
        "pro_monthly",
        "business_monthly",
    }

    if requested_tier not in allowed_tiers:
        raise HTTPException(
            status_code=400,
            detail=("Invalid requestedTier. " f"Allowed: {sorted(allowed_tiers)}"),
        )

    db = get_db()
    _auth_user, user_ref, _user_doc = _get_admin_target_user(
        db,
        target_uid,
    )

    user_ref.set(
        {
            "stripe": {
                "requestedTier": requested_tier,
                "requestedTierAt": gc_firestore.SERVER_TIMESTAMP,
            }
        },
        merge=True,
    )

    return {
        "ok": True,
        "uid": target_uid,
        "requestedTier": requested_tier,
    }


@app.post("/admin/users/{target_uid}/tier/clear-request")
def admin_clear_requested_tier(
    target_uid: str,
    authorization: str | None = Header(default=None),
):
    _require_admin_request(authorization)

    db = get_db()
    _auth_user, user_ref, _user_doc = _get_admin_target_user(
        db,
        target_uid,
    )

    user_ref.set(
        {
            "stripe": {
                "requestedTier": gc_firestore.DELETE_FIELD,
                "requestedTierAt": gc_firestore.DELETE_FIELD,
            }
        },
        merge=True,
    )

    return {
        "ok": True,
        "uid": target_uid,
        "requestedTier": None,
    }


# Keep this existing self-service route outside the admin UI.
@app.post("/users/me/tier/clear-request")
def clear_requested_tier(
    authorization: str | None = Header(default=None),
):
    uid, _email, _claims = require_user(authorization)

    get_db().collection("users").document(uid).set(
        {
            "stripe": {
                "requestedTier": gc_firestore.DELETE_FIELD,
                "requestedTierAt": gc_firestore.DELETE_FIELD,
            }
        },
        merge=True,
    )

    return {"ok": True}


# ---------- Feature tutorial onboarding ----------

_TUTORIAL_FEATURE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@app.get("/users/me/tutorials")
def get_my_tutorials(authorization: str | None = Header(default=None)):
    uid, _email, _claims = require_user(authorization)
    user_doc = get_db().collection("users").document(uid).get().to_dict() or {}
    tutorials_seen = user_doc.get("tutorialsSeen") or {}
    if not isinstance(tutorials_seen, dict):
        tutorials_seen = {}
    return {"tutorialsSeen": tutorials_seen}


@app.post("/users/me/tutorials/{feature}/seen")
def mark_my_tutorial_seen(
    feature: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, _claims = require_user(authorization)
    feature = (feature or "").strip()
    if not _TUTORIAL_FEATURE_RE.fullmatch(feature):
        raise HTTPException(status_code=400, detail="Invalid tutorial feature.")

    get_db().collection("users").document(uid).set(
        {
            "tutorialsSeen": {feature: True},
            "tutorialSeenAt": {feature: gc_firestore.SERVER_TIMESTAMP},
        },
        merge=True,
    )
    return {"ok": True, "feature": feature, "seen": True}


# ---------- Subscription sync ----------


@app.post("/admin/users/{target_uid}/subscription/sync")
def admin_sync_user_subscription(
    target_uid: str,
    authorization: str | None = Header(default=None),
):
    _require_admin_request(authorization)

    db = get_db()
    _auth_user, user_ref, user_doc = _get_admin_target_user(
        db,
        target_uid,
    )

    stripe_object = user_doc.get("stripe") or {}
    customer_id = (stripe_object.get("customerId") or "").strip()

    if not customer_id:
        raise HTTPException(
            status_code=400,
            detail="This user does not have a billing customer ID.",
        )

    try:
        subscriptions = stripe.Subscription.list(
            customer=customer_id,
            status="all",
            limit=10,
            expand=["data.items"],
        )

        if not subscriptions.data:
            user_ref.set(
                {
                    "stripe": {
                        "customerId": customer_id,
                        "status": "inactive",
                        "updatedAt": gc_firestore.SERVER_TIMESTAMP,
                    }
                },
                merge=True,
            )

            return {
                "ok": True,
                "uid": target_uid,
                "customerId": customer_id,
                "subscriptionId": None,
                "status": "inactive",
                "subscriptionStatus": None,
                "tier": None,
                "priceId": None,
                "currentPeriodStart": None,
                "currentPeriodEnd": None,
                "message": "No subscription exists for this customer.",
            }

        status_priority = {
            "active": 0,
            "trialing": 1,
            "past_due": 2,
            "incomplete": 3,
            "unpaid": 4,
            "paused": 5,
            "canceled": 6,
        }

        latest = sorted(
            subscriptions.data,
            key=lambda subscription: (
                status_priority.get(
                    subscription.get("status") or "",
                    99,
                ),
                -_safe_int(subscription.get("created")),
            ),
        )[0]

        subscription_id = latest.get("id")
        subscription_status = latest.get("status") or "inactive"

        if subscription_status in {
            "active",
            "trialing",
            "past_due",
        }:
            app_status = subscription_status
        else:
            app_status = "inactive"

        items = (latest.get("items") or {}).get("data") or []

        price_id = None
        resolved_tier = None

        if items and items[0].get("price"):
            price_id = items[0]["price"].get("id")
            resolved_tier = price_id_to_tier(price_id)

        period_start, period_end = extract_subscription_period(latest)

        stripe_update = {
            "customerId": customer_id,
            "subscriptionId": subscription_id,
            "status": app_status,
            "updatedAt": gc_firestore.SERVER_TIMESTAMP,
        }

        if price_id:
            stripe_update["priceId"] = price_id

        if resolved_tier:
            stripe_update["tier"] = resolved_tier

        if period_start:
            stripe_update["currentPeriodStart"] = int(period_start)

        if period_end:
            stripe_update["currentPeriodEnd"] = int(period_end)

        user_ref.set(
            {"stripe": stripe_update},
            merge=True,
        )

        return {
            "ok": True,
            "uid": target_uid,
            "customerId": customer_id,
            "subscriptionId": subscription_id,
            "status": app_status,
            "subscriptionStatus": subscription_status,
            "tier": resolved_tier,
            "priceId": price_id,
            "currentPeriodStart": period_start,
            "currentPeriodEnd": period_end,
        }

    except HTTPException:
        raise

    except Exception as exc:
        print(
            "ADMIN SUBSCRIPTION SYNC ERROR:",
            repr(exc),
        )
        traceback.print_exc()

        raise HTTPException(
            status_code=500,
            detail=f"Could not sync subscription: {exc}",
        )


# --- Video Credit Usage (My Account + Dashboard compatibility) ---
@app.get("/video/usage")
def get_video_usage(authorization: str | None = Header(default=None)):
    uid, _email, _claims = require_user(authorization)
    db = get_db()

    user_snap = db.collection("users").document(uid).get()
    user_doc = user_snap.to_dict() or {}
    user_doc = ensure_stripe_period_for_user(db, uid, user_doc)

    tier, _status = get_tier_and_status(user_doc)
    usage = peek_resource(db, uid, tier, "video_credits", user_doc)

    return {
        **usage,
        "enabled": int(usage.get("cap") or 0) > 0,
        "tier": tier,
        "unit": "video_credits",
    }


@app.get("/download-image/{job_id}")
async def download_image(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    snap = db.collection("image_jobs").document(job_id).get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Image job not found.")

    data = snap.to_dict() or {}

    if not admin and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    image_url = data.get("imageUrl")
    if not image_url:
        raise HTTPException(status_code=404, detail="No image URL found for this job.")

    try:
        r = requests.get(image_url, timeout=30)
        r.raise_for_status()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not fetch image: {e}")

    product_name = (data.get("productName") or "adgen-image").strip()
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", product_name).strip("-").lower()
    filename = f"{safe_name or 'adgen-image'}-{job_id[:8]}.png"

    return StreamingResponse(
        io.BytesIO(r.content),
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/image/jobs")
async def list_image_jobs(
    authorization: str | None = Header(default=None),
    limit: int = Query(24, ge=1, le=100),
    cursor: int | None = Query(None, description="createdAt cursor (unix seconds)"),
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    q = (
        db.collection("image_jobs")
        .where("uid", "==", uid)
        .order_by("createdAt", direction=gc_firestore.Query.DESCENDING)
        .limit(limit)
    )

    if cursor is not None:
        q = q.start_after({"createdAt": cursor})

    items = []
    last_created_at = None
    for snap in q.stream():
        data = snap.to_dict() or {}
        if not admin and data.get("uid") != uid:
            continue
        data["id"] = snap.id
        items.append(data)
        last_created_at = data.get("createdAt")

    return {"items": items, "nextCursor": last_created_at}


@app.get("/image/jobs/{job_id}")
async def get_image_job(
    job_id: str,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    ref = db.collection("image_jobs").document(job_id)
    snap = ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Job not found.")

    data = snap.to_dict() or {}
    if not admin and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    data["id"] = snap.id
    return data


@app.delete("/image/jobs/{job_id}")
def delete_image_job(job_id: str, authorization: str | None = Header(default=None)):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()
    ref = db.collection("image_jobs").document(job_id)
    snap = ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Image job not found.")
    data = snap.to_dict() or {}
    if not admin and data.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")
    if data.get("storageState") != "deleted":
        path = data.get("storagePath")
        if path:
            delete_firebase_storage_object(path)
        release_storage_asset(
            db,
            data.get("uid") or uid,
            size_bytes=int(data.get("fileSizeBytes") or 0),
            asset_type="image",
        )
    ref.delete()
    return {"ok": True, "jobId": job_id}


@app.post("/creative/performance/{kind}/{job_id}")
async def update_creative_performance(
    kind: str,
    job_id: str,
    payload: PerformanceUpdate,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
):
    uid, _email, claims = require_user(authorization)
    db = get_db()

    gate = require_pro_or_business_for_performance(db, uid, claims)
    admin = gate["admin"]

    kind = (kind or "").strip().lower()
    if kind not in {"image", "video"}:
        raise HTTPException(status_code=400, detail="kind must be 'image' or 'video'.")

    collection = "image_jobs" if kind == "image" else "video_jobs"

    ref = db.collection(collection).document(job_id)
    snap = ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Creative not found.")

    doc = snap.to_dict() or {}
    if not admin and doc.get("uid") != uid:
        raise HTTPException(status_code=403, detail="Forbidden.")

    perf = payload.model_dump(exclude_none=True)

    # Delivery/outcome validation.
    impressions = perf.get("impressions")
    clicks = perf.get("clicks")
    conversions = perf.get("conversions")

    if impressions is not None and impressions < 0:
        raise HTTPException(
            status_code=400,
            detail="impressions must be >= 0.",
        )
    if clicks is not None and clicks < 0:
        raise HTTPException(
            status_code=400,
            detail="clicks must be >= 0.",
        )
    if conversions is not None and conversions < 0:
        raise HTTPException(
            status_code=400,
            detail="conversions must be >= 0.",
        )
    if (
        impressions is not None
        and clicks is not None
        and clicks > impressions
    ):
        raise HTTPException(
            status_code=400,
            detail="clicks cannot exceed impressions.",
        )

    # Percent validation (0-100)
    pct_fields = {
        "ctr",
        "thumb_stop_rate",
        "view_3s",
        "view_6s",
        "hold_rate",
        "conversion_rate",
    }
    for k in list(perf.keys()):
        if k in pct_fields and perf[k] is not None:
            if perf[k] < 0 or perf[k] > 100:
                raise HTTPException(
                    status_code=400, detail=f"{k} must be between 0 and 100."
                )

    # Money validation
    spend = perf.get("spend")
    revenue = perf.get("revenue")
    cpm = perf.get("cpm")
    if spend is not None and spend < 0:
        raise HTTPException(status_code=400, detail="spend must be >= 0.")
    if revenue is not None and revenue < 0:
        raise HTTPException(status_code=400, detail="revenue must be >= 0.")
    if cpm is not None and cpm < 0:
        raise HTTPException(status_code=400, detail="cpm must be >= 0.")

    # Notes cleanup
    if "notes" in perf and perf["notes"] is not None:
        perf["notes"] = perf["notes"].strip()[:800]

    # Derive consistent metrics from the raw values whenever possible.
    if impressions is not None and impressions > 0 and clicks is not None:
        perf["ctr"] = round((clicks / impressions) * 100.0, 4)

    if spend is not None and clicks is not None and clicks > 0:
        perf["cpc"] = round(spend / clicks, 4)

    if (
        spend is not None
        and conversions is not None
        and conversions > 0
    ):
        perf["cpa"] = round(spend / conversions, 4)

    if spend is not None and impressions is not None and impressions > 0:
        perf["cpm"] = round((spend / impressions) * 1000.0, 4)

    if spend is not None and revenue is not None and spend > 0:
        perf["roas"] = round(revenue / spend, 4)
    else:
        perf.pop("roas", None)

    perf["updatedAt"] = int(time.time())
    perf["updatedBy"] = uid

    ref.set({"performance": perf}, merge=True)

    # Refresh Performance Intelligence after the user's manual metrics save.
    # The existing save response stays fast because analysis runs as a
    # FastAPI background task.
    try:
        from performance_intelligence.adapters.manual import (
            ingest_manual_creative,
        )
        from performance_intelligence.store import rebuild_summary

        def _refresh_performance_intelligence():
            ingest_manual_creative(
                uid=uid,
                kind=kind,
                job_id=job_id,
                analyze_media=True,
            )
            rebuild_summary(uid)

        background_tasks.add_task(_refresh_performance_intelligence)
        intelligence_refresh_queued = True
    except Exception as exc:
        intelligence_refresh_queued = False
        print(
            "PERFORMANCE INTELLIGENCE QUEUE ERROR:",
            repr(exc),
            flush=True,
        )

    return {
        "ok": True,
        "kind": kind,
        "jobId": job_id,
        "performance": perf,
        "intelligenceRefreshQueued": intelligence_refresh_queued,
    }


# --- Shared insights implementation (we'll call it from BOTH /insights and /creative-insights) ---
async def _creative_insights_impl(
    authorization: str | None,
    limit: int,
    min_spend: float,
):
    uid, _email, claims = require_user(authorization)
    admin = is_admin(claims)
    db = get_db()

    # Gate: Pro/Business only (admins bypass)
    if not admin:
        user_snap = db.collection("users").document(uid).get()
        user_doc = user_snap.to_dict() or {}
        tier, status = get_tier_and_status(user_doc)

        allowed_statuses = {"active", "trialing"}
        if status not in allowed_statuses and tier not in (None, "trial_monthly"):
            raise HTTPException(
                status_code=402,
                detail="Subscription inactive. Please subscribe to continue.",
            )
        require_pro_or_business(tier)

    def fetch_jobs(col_name: str) -> List[dict]:
        q = (
            db.collection(col_name)
            .where("uid", "==", uid)
            .order_by("createdAt", direction=gc_firestore.Query.DESCENDING)
            .limit(limit)
        )
        docs = []
        for snap in q.stream():
            docs.append({"id": snap.id, **(snap.to_dict() or {})})
        return docs

    image_docs = fetch_jobs("image_jobs")
    video_docs = fetch_jobs("video_jobs")

    items = []
    for d in image_docs:
        if not _has_perf(d):
            continue
        snap = _creative_snapshot("image", d["id"], d)
        spend = _safe_num((snap["performance"] or {}).get("spend")) or 0.0
        if spend < min_spend:
            continue
        items.append(snap)

    for d in video_docs:
        if not _has_perf(d):
            continue
        snap = _creative_snapshot("video", d["id"], d)
        spend = _safe_num((snap["performance"] or {}).get("spend")) or 0.0
        if spend < min_spend:
            continue
        items.append(snap)

    top_by_roas = _rank(items, "roas", desc=True)[:5]
    top_by_ctr = _rank(items, "ctr", desc=True)[:5]
    lowest_cpa = _rank_low(items, "cpa")[:5]
    lowest_cpm = _rank_low(items, "cpm")[:5]

    all_roas = [_safe_num((x.get("performance") or {}).get("roas")) for x in items]
    all_ctr = [_safe_num((x.get("performance") or {}).get("ctr")) for x in items]
    all_cpa = [_safe_num((x.get("performance") or {}).get("cpa")) for x in items]
    all_cpm = [_safe_num((x.get("performance") or {}).get("cpm")) for x in items]

    summary = {
        "count_with_performance": len(items),
        "avg_roas": _avg([x for x in all_roas if x is not None]),
        "avg_ctr": _avg([x for x in all_ctr if x is not None]),
        "avg_cpa": _avg([x for x in all_cpa if x is not None]),
        "avg_cpm": _avg([x for x in all_cpm if x is not None]),
        "weighted_roas": _weighted_roas(items),
        "min_spend_filter": min_spend,
        "limit": limit,
    }

    best_platform = _group_best(items, "platform", min_spend=min_spend)
    best_tone = _group_best(items, "tone", min_spend=min_spend)
    best_style = _group_best(
        [x for x in items if x["kind"] == "image"], "stylePreset", min_spend=min_spend
    )

    ratio_groups = defaultdict(list)
    for it in items:
        ratio = it.get("ratio")
        if not ratio:
            continue
        spend = _safe_num((it.get("performance") or {}).get("spend")) or 0.0
        if spend < min_spend:
            continue
        ratio_groups[ratio].append(it)

    ratio_rows = []
    for ratio, arr in ratio_groups.items():
        ratio_rows.append(
            {
                "value": ratio,
                "count": len(arr),
                "weighted_roas": _weighted_roas(arr),
                "avg_ctr": _avg(
                    [
                        _safe_num((x.get("performance") or {}).get("ctr"))
                        for x in arr
                        if _safe_num((x.get("performance") or {}).get("ctr"))
                        is not None
                    ]
                ),
                "avg_cpa": _avg(
                    [
                        _safe_num((x.get("performance") or {}).get("cpa"))
                        for x in arr
                        if _safe_num((x.get("performance") or {}).get("cpa"))
                        is not None
                    ]
                ),
                "avg_cpm": _avg(
                    [
                        _safe_num((x.get("performance") or {}).get("cpm"))
                        for x in arr
                        if _safe_num((x.get("performance") or {}).get("cpm"))
                        is not None
                    ]
                ),
            }
        )
    ratio_rows.sort(
        key=lambda r: (r["weighted_roas"] if r["weighted_roas"] is not None else -1e18),
        reverse=True,
    )
    best_ratio = {
        "best": ratio_rows[0] if ratio_rows else None,
        "rows": ratio_rows[:10],
    }

    guidance_parts = []
    if best_platform.get("best") and best_platform["best"].get("value"):
        guidance_parts.append(f"Best platform: {best_platform['best']['value']}")
    if best_tone.get("best") and best_tone["best"].get("value"):
        guidance_parts.append(f"Best tone: {best_tone['best']['value']}")
    if best_style.get("best") and best_style["best"].get("value"):
        guidance_parts.append(f"Best image style: {best_style['best']['value']}")
    if best_ratio.get("best") and best_ratio["best"].get("value"):
        guidance_parts.append(f"Best ratio: {best_ratio['best']['value']}")

    return {
        "summary": summary,
        "top": {
            "by_roas": top_by_roas,
            "by_ctr": top_by_ctr,
            "lowest_cpa": lowest_cpa,
            "lowest_cpm": lowest_cpm,
        },
        "patterns": {
            "platform": best_platform,
            "tone": best_tone,
            "image_stylePreset": best_style,
            "ratio": best_ratio,
        },
        "guidance": " • ".join(guidance_parts) if guidance_parts else "",
    }


@app.get("/creative-insights")
async def creative_insights(
    authorization: str | None = Header(default=None),
    limit: int = Query(200, ge=10, le=1000),
    min_spend: float = Query(0.0, ge=0.0),
):
    return await _creative_insights_impl(authorization, limit, min_spend)


@app.get("/insights")
async def insights(
    authorization: str | None = Header(default=None),
    limit: int = Query(200, ge=10, le=1000),
    min_spend: float = Query(0.0, ge=0.0),
):
    return await _creative_insights_impl(authorization, limit, min_spend)


@app.get("/winners/profile")
async def winners_profile(
    authorization: str | None = Header(default=None),
    kind: str | None = Query(None, description="image | video | None"),
    limit: int = Query(200, ge=10, le=1000),
    min_spend: float = Query(0.0, ge=0.0),
):
    """
    Returns a structured winners profile based on marked_successful creatives.
    This is used by 'Use My Winners' to inject structured signals instead of text blobs.
    """

    # Reuse your existing insights logic
    insights = await _creative_insights_impl(authorization, limit, min_spend)

    # Pull all top items (already filtered by spend etc.)
    items = []
    items.extend(insights.get("top", {}).get("by_roas", []) or [])
    items.extend(insights.get("top", {}).get("by_ctr", []) or [])

    # Deduplicate
    seen = set()
    winners = []
    for it in items:
        key = f"{it.get('kind')}:{it.get('id')}"
        if key in seen:
            continue
        seen.add(key)
        winners.append(it)

    if kind in {"image", "video"}:
        winners = [w for w in winners if w.get("kind") == kind]

    if not winners:
        return {"count": 0, "profile": {}}

    # Aggregate structured signals
    platforms = Counter()
    tones = Counter()
    ratios = Counter()

    for w in winners:
        if w.get("platform"):
            platforms[w["platform"]] += 1
        if w.get("tone"):
            tones[w["tone"]] += 1
        if w.get("ratio"):
            ratios[w["ratio"]] += 1

    def top(counter):
        if not counter:
            return None
        return counter.most_common(1)[0][0]

    profile = {
        "top_platform": top(platforms),
        "top_tone": top(tones),
        "top_ratio": top(ratios),
        "winner_count": len(winners),
    }

    return {
        "count": len(winners),
        "profile": profile,
    }


# ---------------- Stripe routes ----------------
app.include_router(stripe_router)



























































