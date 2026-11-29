"""Trial-specific lifecycle messages. Existing campaign cooldowns remain untouched."""
import os
import time
from datetime import datetime, timezone
from auth_helpers import get_db
from billing_schedule import PLAN_LABELS, trial_renewal_message
from .config import get_email_config
from .email_service import send_email_once, _first_name
from .templates import render_lifecycle_campaign_email
from .pro_trial_schedule import select_trial_message


def trial_email_enabled():
    return os.getenv('ADGEN_PRO_TRIAL_EMAILS_ENABLED', 'false').lower() == 'true'


def process_trial_email(uid, user_doc, recipient, display_name, *, test_mode=False, campaign_key=None):
    info = user_doc.get('stripe') or {}
    if not info.get('isProTrial'):
        return None
    now = int(time.time())
    sub_id = info.get('subscriptionId')
    # Do not suppress ordinary paid/Free lifecycle forever after the transition.
    in_trial = not info.get('trialPaid') and info.get('rawStatus') not in {'canceled', 'incomplete_expired'}
    pending_outcome = bool(info.get('trialEnd') and now <= int(info['trialEnd']) + 7*86400)
    if not in_trial and not pending_outcome:
        return None
    if not trial_email_enabled() and not test_mode:
        return {'sent': False, 'skipped': True, 'reason': 'trial_email_disabled'} if in_trial else None
    if not pending_outcome and in_trial and info.get('trialEnd') and now > int(info['trialEnd']) + 7*86400:
        return None
    if not sub_id:
        return {'sent': False, 'skipped': True, 'reason': 'missing_trial_subscription'}
    # Refresh Stripe directly before any billing reminder. Never assume an old Firestore
    # trial snapshot still means the customer will be billed.
    import stripe
    from stripe_server import persist_subscription
    current = stripe.Subscription.retrieve(sub_id, expand=['items.data.price'])
    info = persist_subscription(get_db(), uid, current)
    if info.get('subscriptionId') != sub_id:
        return None
    analyzed = get_db().collection('customer_intelligence_profiles').document(uid).get().to_dict() or {}
    analyzed = bool((analyzed.get('counters') or {}).get('campaignAnalyses'))
    key = select_trial_message(info, now, analyzed=analyzed)
    if not key:
        return {'sent': False, 'skipped': True, 'reason': 'no_trial_message_due'} if in_trial else None
    if campaign_key and campaign_key != key:
        return {'sent': False, 'skipped': True, 'reason': 'different_trial_message_due'}
    if os.getenv(f'EMAIL_CAMPAIGN_{key.upper()}', 'true').lower() != 'true' and not test_mode:
        return {'sent': False, 'skipped': True, 'reason': 'trial_campaign_disabled'}
    deadline = datetime.fromtimestamp(int(info['trialEnd']), timezone.utc).strftime('%B %d, %Y at %H:%M UTC')
    billing = trial_renewal_message(info, deadline)
    paid_tier = info.get('tier') or 'pro_monthly'
    paid_label = PLAN_LABELS.get(paid_tier, 'your paid plan')
    converted_body = f'Your first subscription payment has been confirmed. Your {paid_label} plan allowances are now available. Visit My Account to view your current usage limits.'
    if paid_tier == 'pro_monthly':
        converted_body = 'Your first subscription payment has been confirmed. Your full paid Pro allowances are now available, including 100 images, 14 video credits, 20 Optimizer runs and 3 Brand Kits per billing cycle.'
    messages = {
        'pro_trial_welcome': ('Welcome to your Pro free trial', 'Connect Google Ads or Meta Ads, then open Campaign Intelligence to analyze real campaign performance. ' + billing, 'Connect an ad account', '/insights'),
        'pro_trial_day3': ('Discover your campaign insights', 'You can run up to 10 campaign analyses during your trial. Connect an advertising account and select Analyze Campaigns to find opportunities in your active campaigns.', 'Analyze campaigns', '/insights'),
        'pro_trial_day7': ('Your Pro trial is ending soon', billing, 'Manage or cancel trial', '/account'),
        'pro_trial_day9': ('Final reminder: your Pro trial is ending', billing, 'Manage or cancel trial', '/account'),
        'pro_trial_converted': (f'Welcome to {paid_label}', converted_body, 'Open workspace', '/dashboard'),
        'pro_trial_canceled': ('Your Pro trial has ended', 'Your trial has ended without converting to paid Pro. If you want a lower-cost way to keep analyzing campaigns, Starter is $34.99/month plus applicable tax, with one advertising platform (Google Ads or Meta Ads) and 3 campaign analyses per billing cycle. You can also stay on Free.', 'Compare plans', '/subscribe?upgrade=1'),
        'pro_trial_payment_failed': ('Your subscription payment needs attention', 'Your trial has ended and your first subscription payment has not been confirmed. Paid plan allowances remain unavailable. Visit My Account to review your payment method and billing status.', 'Manage billing', '/account'),
    }
    title, body, label, path = messages[key]
    subject, html = render_lifecycle_campaign_email(campaign_key=key, first_name=_first_name(display_name, recipient), title=title, body=body, cta_label=label, cta_url=get_email_config().app_url+path, tier=paid_tier if key == 'pro_trial_converted' else 'pro_monthly')
    email_key = f'pro_trial:{sub_id}:{key}'
    if test_mode:
        email_key = f'test:{email_key}:{now}'
    result = send_email_once(uid=uid, recipient=recipient, email_key=email_key,
        category='test' if test_mode else 'trial_billing' if key in {'pro_trial_day7','pro_trial_day9','pro_trial_converted','pro_trial_payment_failed'} else 'trial_lifecycle',
        subject=subject, html=html, metadata={'campaign': key, 'subscriptionId': sub_id, 'testMode': test_mode})
    # Once outcome mail is delivered, resume normal lifecycle on subsequent scans.
    if result.get('skipped') and result.get('sent') and not in_trial:
        return None
    return {**result, 'campaign': key}
