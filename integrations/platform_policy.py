"""Starter allows one connected advertising platform; existing dual connections
are suspended until the owner disconnects one. History is not deleted."""
from fastapi import HTTPException
from google.cloud import firestore
from firebase_admin import auth as firebase_auth
from auth_helpers import get_db
from usage_caps import get_tier_and_status
from entitlements import require_campaign_access

from .platform_rules import PLATFORMS, MESSAGE, CONFLICT, blocked, allowed_filter


def snapshot(db, uid, tx=None):
    def read(ref):
        return (ref.get(transaction=tx) if tx is not None else ref.get()).to_dict() or {}
    data = read(db.collection('users').document(uid))
    refs = {p: db.collection(p + '_connections').document(uid) for p in PLATFORMS}
    docs = {p: read(ref) for p, ref in refs.items()}
    tier, status = get_tier_and_status(data)
    connected = [p for p in PLATFORMS if docs[p].get('status') == 'connected']
    return tier, status, connected, refs, docs


def starter_state(user):
    if user.get('is_admin'):
        return False, []
    tier, _, connected, _, _ = snapshot(get_db(), user['uid'])
    return tier == 'starter_monthly', connected


def require_platform(user, platform):
    limited, connected = starter_state(user)
    if limited and blocked(platform, connected):
        raise HTTPException(409, CONFLICT if len(connected) > 1 else MESSAGE)


def filter_for_user(user, requested):
    limited, connected = starter_state(user)
    return allowed_filter(requested, connected) if limited else requested


def status_fields(user, platform):
    limited, connected = starter_state(user)
    return {'starterSinglePlatform': limited, 'platformBlocked': limited and blocked(platform, connected),
            'connectedPlatforms': connected if limited else []}


def save_authorized_connection(uid, platform, payload_factory):
    # Recheck plan at OAuth callback, and serialize simultaneous Google/Meta callbacks
    # by reading both connection docs in the same Firestore transaction.
    db = get_db()
    admin = (firebase_auth.get_user(uid).custom_claims or {}).get('role') == 'admin'
    @firestore.transactional
    def save(tx):
        tier, status, connected, refs, docs = snapshot(db, uid, tx)
        if not admin:
            if status not in ('active', 'trialing'):
                raise HTTPException(402, 'An active subscription is required.')
            require_campaign_access(tier)
            if tier == 'starter_monthly' and blocked(platform, connected):
                raise HTTPException(409, MESSAGE)
        tx.set(refs[platform], payload_factory(docs[platform]), merge=True)
    save(db.transaction())
