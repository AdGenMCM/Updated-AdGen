"""Pure trial message selection; timestamps are Stripe UTC seconds."""
DAY = 86400


def select_trial_message(info, now, *, analyzed=False):
    start, end = int(info.get('trialStart') or 0), int(info.get('trialEnd') or 0)
    if not info.get('isProTrial') or not start or not end:
        return None
    if info.get('trialPaid'):
        if info.get('status') == 'active' and now <= end + 7*DAY:
            return 'pro_trial_converted'
        return None
    raw = info.get('rawStatus') or info.get('status')
    if raw in {'canceled', 'incomplete_expired'}:
        return 'pro_trial_canceled' if now <= end + 7*DAY else None
    if raw in {'past_due', 'unpaid', 'incomplete'} and now >= end:
        return 'pro_trial_payment_failed' if now <= end + 7*DAY else None
    if raw != 'trialing' or now >= end or info.get('cancelAtPeriodEnd') or (info.get('accessEndsAt') and int(info['accessEndsAt']) <= end):
        return None
    remaining = end - now
    if remaining <= DAY + 12*3600:
        return 'pro_trial_day9'
    if remaining <= 3*DAY + 12*3600 and remaining > DAY + 12*3600:
        return 'pro_trial_day7'
    if start <= now < start + 2*DAY:
        return 'pro_trial_welcome'
    if start + 2*DAY <= now < start + 5*DAY and not analyzed:
        return 'pro_trial_day3'
    return None
