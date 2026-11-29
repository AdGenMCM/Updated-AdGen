"""Pure single-platform policy decisions, independent of Firebase."""
from fastapi import HTTPException

PLATFORMS = ('google_ads', 'meta_ads')
MESSAGE = 'Starter supports Google Ads OR Meta Ads, one platform at a time. Disconnect the other platform or upgrade to Pro.'
CONFLICT = 'Starter supports one platform. Disconnect either Google Ads or Meta Ads to continue. Your saved campaign history is retained.'


def blocked(platform, connected):
    return any(p != platform for p in connected)


def allowed_filter(requested, connected):
    if len(connected) > 1:
        raise HTTPException(409, CONFLICT)
    if not connected:
        raise HTTPException(409, 'Connect Google Ads or Meta Ads before analyzing campaigns.')
    if requested not in ('all', connected[0]):
        raise HTTPException(403, MESSAGE)
    return connected[0]

