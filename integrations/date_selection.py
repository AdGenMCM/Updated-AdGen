"""Shared range validation for the Insights tabs and Campaign Intelligence."""
from datetime import date, timedelta
from calendar import monthrange
import re

PRESETS = frozenset({"TODAY", "YESTERDAY", "LAST_7_DAYS", "LAST_14_DAYS", "LAST_30_DAYS", "LAST_90_DAYS", "THIS_MONTH", "LAST_MONTH", "MAXIMUM"})
MAX_CUSTOM_DAYS = 90


def custom_bounds(value: str, *, today: date | None = None) -> tuple[date, date]:
    today = today or date.today()
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}:[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Choose a valid start and end date (YYYY-MM-DD).")
    try:
        start, end = (date.fromisoformat(part) for part in value.split(":"))
    except ValueError as exc:
        raise ValueError("Choose valid calendar dates.") from exc
    if start > end:
        raise ValueError("Start date must be on or before end date.")
    if end > today:
        raise ValueError("End date must not be in the future.")
    if (end - start).days + 1 > MAX_CUSTOM_DAYS:
        raise ValueError("Choose a custom date range of 90 days or less.")
    return start, end


def normalize_selection(value: str) -> str:
    value = str(value or "LAST_30_DAYS").strip().upper()
    if value in PRESETS:
        return value
    start, end = custom_bounds(value)
    return f"{start.isoformat()}:{end.isoformat()}"


def last_completed_days(days: int, *, today: date | None = None) -> tuple[date, date]:
    end = (today or date.today()) - timedelta(days=1)
    return end - timedelta(days=days - 1), end


def preceding_period(start: date, end: date) -> tuple[date, date]:
    previous_end = start - timedelta(days=1)
    return previous_end - (end - start), previous_end


def google_maximum_start(today: date) -> date:
    # Google v24+ supports up to 37 months at daily granularity.
    month_index = today.year * 12 + today.month - 1 - 37
    year, month = divmod(month_index, 12)
    month += 1
    # One-day cushion for serving-account timezone differences.
    return date(year, month, min(today.day, monthrange(year, month)[1])) + timedelta(days=1)
