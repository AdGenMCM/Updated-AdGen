from __future__ import annotations

import time
from typing import Any

import requests
from google.auth.exceptions import RefreshError
from integrations.friendly_errors import provider_error, google_refresh_error, reconnect_message
from integrations.date_selection import normalize_selection, custom_bounds, preceding_period
from fastapi import APIRouter, Depends, HTTPException, Query

from integrations.google_ads.service import fetch_campaign_summary, fetch_daily_campaign_history
from integrations.google_ads.store import (
    get_connection as get_google_connection,
    save_sync_summary as save_google_sync_summary,
    save_daily_campaign_performance as save_google_daily,
)
from integrations.meta_ads.service import sync_campaign_performance as sync_meta_campaign_performance
from integrations.meta_ads.store import (
    get_connection as get_meta_connection,
    save_campaign_sync as save_meta_campaign_sync,
    save_campaign_sync_error as save_meta_sync_error,
    save_daily_campaign_performance as save_meta_daily,
)

from .auth import require_campaign_intelligence_user
from integrations.platform_policy import filter_for_user, starter_state
from .analysis_usage import reserve_analysis, refund_analysis
from .models import CampaignAnalysisRequest, CampaignBriefingResponse
from .service import build_briefing
from .store import list_briefings
from auth_helpers import get_db
from customer_intelligence.trial_events import milestone
from usage_caps import get_tier_and_status
from trial_policy import trial_phase

router = APIRouter(prefix="/campaign-intelligence", tags=["Campaign Intelligence"])


def _error_text(exc: Exception, platform: str) -> str:
    label = "Google Ads" if platform == "google_ads" else "Meta Ads"
    if isinstance(exc, ValueError) and str(exc).startswith(("Choose a more recent Google Ads date range.", "Choose a custom date range", "Start date must", "End date must")):
        return str(exc)
    if isinstance(exc, RefreshError):
        return google_refresh_error(exc)
    if isinstance(exc, requests.HTTPError):
        return provider_error(label, exc)
    if isinstance(exc, requests.RequestException):
        return f"Could not reach {label}. Try refreshing again shortly."
    return f"Could not refresh {label}. Check your connection in Insights and try again."


def _validated_selection(value: str) -> str:
    try:
        return normalize_selection(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _previous_selection(value: str) -> str | None:
    if ":" not in value:
        return None
    start, end = preceding_period(*custom_bounds(value))
    return f"{start.isoformat()}:{end.isoformat()}"


def _sync_google(uid: str, date_range: str) -> dict[str, Any]:
    connection = get_google_connection(uid) or {}
    customer_id = connection.get("selectedCustomerId")
    if connection.get("status") != "connected" or not customer_id:
        return {"platform": "google_ads", "status": "skipped", "message": "Google Ads is not connected or no account is selected."}

    report = fetch_campaign_summary(
        uid,
        customer_id=customer_id,
        login_customer_id=connection.get("loginCustomerId"),
        start_date=date_range,
    )
    daily = fetch_daily_campaign_history(
        uid,
        customer_id=customer_id,
        login_customer_id=connection.get("loginCustomerId"),
        start_date=date_range,
    )
    previous_range = _previous_selection(date_range)
    previous_rows = []
    if previous_range:
        previous = fetch_daily_campaign_history(
            uid, customer_id=customer_id, login_customer_id=connection.get("loginCustomerId"),
            start_date=previous_range,
        )
        previous_rows = previous.get("dailyCampaignPerformance") or []
    synced_at = int(time.time())
    save_google_sync_summary(
        uid,
        summary=report.get("summary") or {},
        campaigns=report.get("campaigns") or [],
        synced_at=synced_at,
        date_range=report.get("dateRange") or date_range,
        campaign_context_warning=report.get("campaignContextWarning"),
    )
    save_google_daily(
        uid,
        account_id=customer_id,
        rows=(daily.get("dailyCampaignPerformance") or []) + previous_rows,
        synced_at=synced_at,
    )
    return {
        "platform": "google_ads",
        "status": "success",
        "campaignCount": len(report.get("campaigns") or []),
        "historyRows": len(daily.get("dailyCampaignPerformance") or []),
        "syncedAt": synced_at,
    }


def _sync_meta(uid: str, date_range: str) -> dict[str, Any]:
    connection = get_meta_connection(uid) or {}
    account_id = connection.get("selectedAdAccountId")
    if connection.get("status") != "connected" or not account_id:
        return {"platform": "meta_ads", "status": "skipped", "message": "Meta Ads is not connected or no account is selected."}

    try:
        if 0 < float(connection.get("tokenExpiresAt") or 0) <= time.time():
            return {"platform": "meta_ads", "status": "error", "message": reconnect_message("Meta Ads")}
        result = sync_meta_campaign_performance(uid, date_range=date_range)
        previous_range = _previous_selection(date_range)
        previous_rows = []
        if previous_range:
            previous = sync_meta_campaign_performance(uid, date_range=previous_range)
            previous_rows = previous.get("dailyCampaignPerformance") or []
        save_meta_campaign_sync(
            uid,
            date_range=result.get("dateRange") or date_range,
            summary=result.get("summary") or {},
            campaigns=result.get("campaigns") or [],
            ad_sets=result.get("adSets") or [],
            ad_set_context_warning=result.get("adSetContextWarning"),
        )
        save_meta_daily(
            uid,
            account_id=account_id,
            rows=(result.get("dailyCampaignPerformance") or []) + previous_rows,
        )
        return {
            "platform": "meta_ads",
            "status": "success",
            "campaignCount": len(result.get("campaigns") or []),
            "historyRows": len(result.get("dailyCampaignPerformance") or []),
            "syncedAt": int(time.time()),
        }
    except Exception as exc:
        save_meta_sync_error(uid, _error_text(exc, "meta_ads"))
        raise


@router.get("/briefing", response_model=CampaignBriefingResponse)
def campaign_intelligence_briefing(
    date_range: str = Query(default="LAST_30_DAYS"),
    platforms: str = Query(default="all"),
    user=Depends(require_campaign_intelligence_user),
):
    platforms = filter_for_user(user, platforms)
    date_range = _validated_selection(date_range)
    try:
        if ":" in date_range:
            for row in list_briefings(user["uid"], limit=100):
                if row.get("dateRange") == date_range and row.get("platformFilter") == platforms:
                    return row
            return {"generatedAt": 0, "dateRange": date_range, "platformFilter": platforms,
                    "headline": "Ready to analyze", "summary": "Select Analyze Campaigns to refresh and analyze this custom date range.",
                    "topPriorityText": "No saved analysis yet.", "campaignsAnalyzed": 0}
        if not user.get("is_admin"):
            data = get_db().collection("users").document(user["uid"]).get().to_dict() or {}
            tier, _ = get_tier_and_status(data)
            if tier == "starter_monthly" or trial_phase(data.get("stripe") or {}) == "trialing":
                for row in list_briefings(user["uid"], limit=100):
                    if row.get("dateRange") == date_range and row.get("platformFilter") == platforms:
                        return row
                return {"generatedAt": int(time.time()), "dateRange": date_range, "platformFilter": platforms,
                        "headline": "Ready to analyze", "summary": "Select Analyze Campaigns to run your first analysis for this selection.",
                        "topPriorityText": "No saved analysis yet.", "campaignsAnalyzed": 0}
        return build_briefing(user["uid"], date_range=date_range, platform_filter=platforms)
    except HTTPException:
        raise
    except Exception as exc:
        print("CAMPAIGN INTELLIGENCE ERROR:", repr(exc), flush=True)
        raise HTTPException(status_code=500, detail="Campaign Intelligence could not prepare the briefing.") from exc


@router.post("/analyze")
def analyze_campaigns(
    payload: CampaignAnalysisRequest,
    user=Depends(require_campaign_intelligence_user),
):
    platform_filter = filter_for_user(user, payload.platforms)
    date_range = _validated_selection(payload.dateRange)
    reservation = reserve_analysis(user)
    try:
        uid = user["uid"]
        platform_results: list[dict[str, Any]] = []

        selected = ["google_ads", "meta_ads"] if platform_filter == "all" else [platform_filter]
        for platform in selected:
            try:
                result = _sync_google(uid, date_range) if platform == "google_ads" else _sync_meta(uid, date_range)
                platform_results.append(result)
            except Exception as exc:
                print(f"CAMPAIGN INTELLIGENCE {platform} SYNC ERROR:", repr(exc), flush=True)
                platform_results.append({
                    "platform": platform,
                    "status": "error",
                    "message": _error_text(exc, platform),
                })

        successful = [item for item in platform_results if item.get("status") == "success"]
        if not successful:
            refund_analysis(reservation)
            reservation = None
            connected_or_error = [item for item in platform_results if item.get("status") != "skipped"]
            if connected_or_error:
                # Keep the page usable and return the last stored briefing context alongside errors.
                return {"ok": False, "partial": True, "platformResults": platform_results, "briefing": None}

        if not successful:
            return {"ok": False, "partial": True, "platformResults": platform_results, "briefing": None}
        briefing = build_briefing(uid, date_range=date_range, platform_filter=platform_filter, successful_platforms={item["platform"] for item in successful})
        if int(briefing.get("campaignsAnalyzed") or 0) > 0:
            milestone(get_db(), uid, "first_campaign_analysis_completed", metadata={"platform": platform_filter, "campaignsAnalyzed": briefing.get("campaignsAnalyzed")})
        return {
            "ok": all(item.get("status") != "error" for item in platform_results),
            "partial": any(item.get("status") in {"error", "skipped"} for item in platform_results),
            "platformResults": platform_results,
            "briefing": briefing,
        }
    except Exception:
        refund_analysis(reservation)
        raise


@router.get("/history")
def campaign_intelligence_history(
    limit: int = Query(default=20, ge=1, le=100),
    user=Depends(require_campaign_intelligence_user),
):
    limited, connected = starter_state(user)
    items = list_briefings(user["uid"], limit=limit)
    if limited:
        items = [row for row in items if len(connected) == 1 and row.get("platformFilter") == connected[0]]
    return {"items": items}
