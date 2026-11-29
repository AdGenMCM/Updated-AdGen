"""Read-only projection of Stripe subscription schedules; never grants access."""
from time import time


def object_id(value):
    return value.get('id') if hasattr(value, 'get') else value


def _seconds(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def price_summary(item, price_to_tier, retrieve_price):
    price = item.get('price') or item.get('plan')
    price_id = object_id(price)
    if not price_id:
        return None
    tier = price_to_tier(price_id)
    if not tier:
        return None
    if not hasattr(price, 'get') or price.get('unit_amount') is None:
        price = retrieve_price(price_id)
    recurring = price.get('recurring') or {}
    # ADGen uses one flat USD recurring price per subscription. Do not invent
    # an invoice total (discounts, credits, tax, etc.) from a catalog price.
    amount = price.get('unit_amount')
    if (price.get('currency') != 'usd' or not isinstance(amount, int)
            or recurring.get('interval') not in {'month', 'year'}
            or (item.get('quantity') or 1) != 1):
        amount = None
    return {'tier': tier, 'priceId': price_id, 'amountMinor': amount,
            'currency': price.get('currency'), 'interval': recurring.get('interval'),
            'intervalCount': recurring.get('interval_count') or 1}


def project_billing(sub, tier, period_end, price_to_tier, retrieve_schedule, retrieve_price, now=None):
    """Return fresh display facts. None clears old Firestore schedule data.

    A scheduled change is informational, not an active entitlement. Unknown
    provider shapes/errors suppress the price disclosure instead of guessing.
    """
    now = int(time() if now is None else now)
    result = {'billingScheduleKnown': False, 'scheduledPlanChange': None,
              'currentRecurringPrice': None, 'subscriptionScheduleId': object_id(sub.get('schedule')),
              'accessEndsAt': None}
    if sub.get('status') not in {'active', 'trialing', 'past_due'}:
        result['billingScheduleKnown'] = True
        return result
    items = (sub.get('items') or {}).get('data') or []
    if len(items) != 1:
        return result
    current_price = price_summary(items[0], price_to_tier, retrieve_price)
    result['currentRecurringPrice'] = current_price
    cancel_at = _seconds(sub.get('cancel_at'))
    if sub.get('cancel_at_period_end') and not cancel_at:
        cancel_at = _seconds(sub.get('trial_end') if sub.get('status') == 'trialing' else period_end)
    schedule_id = result['subscriptionScheduleId']
    if schedule_id:
        schedule = retrieve_schedule(schedule_id)
        if object_id(schedule.get('subscription')) != sub.get('id') or schedule.get('status') != 'active':
            return result
        current_phase = schedule.get('current_phase') or {}
        boundary = _seconds(current_phase.get('end_date'))
        if not boundary:
            return result
        phases = sorted(schedule.get('phases') or [], key=lambda p: _seconds(p.get('start_date')))
        for phase in phases:
            effective_at = _seconds(phase.get('start_date'))
            if effective_at < boundary or effective_at <= now:
                continue
            if cancel_at and cancel_at <= effective_at:
                break
            phase_items = phase.get('items') or []
            if len(phase_items) != 1:
                return result
            upcoming = price_summary(phase_items[0], price_to_tier, retrieve_price)
            if not upcoming:
                return result
            # Detect only an actual change of price, not a same-price phase.
            if upcoming['priceId'] != object_id(items[0].get('price') or items[0].get('plan')):
                result['scheduledPlanChange'] = {**upcoming, 'effectiveAt': effective_at}
                break
        if schedule.get('end_behavior') == 'cancel' and phases:
            final_end = _seconds(phases[-1].get('end_date'))
            if final_end and (not cancel_at or final_end < cancel_at):
                cancel_at = final_end
    result['accessEndsAt'] = cancel_at or None
    if result['scheduledPlanChange'] and cancel_at and cancel_at <= result['scheduledPlanChange']['effectiveAt']:
        result['scheduledPlanChange'] = None
    result['billingScheduleKnown'] = bool(current_price)
    return result


def paid_invoice_tier(invoice, price_to_tier):
    """Read mapped recurring line prices (old and Basil invoice shapes)."""
    tiers = set()
    for line in (invoice.get('lines') or {}).get('data') or []:
        parent = line.get('parent') or {}
        details = parent.get('subscription_item_details') or {}
        if line.get('proration') or details.get('proration'):
            continue
        price = ((line.get('pricing') or {}).get('price_details') or {}).get('price') or line.get('price') or line.get('plan')
        tier = price_to_tier(object_id(price))
        if tier:
            tiers.add(tier)
    return next(iter(tiers)) if len(tiers) == 1 else None


def recurring_label(price):
    price = price or {}
    amount = price.get('amountMinor')
    interval = price.get('interval')
    if not isinstance(amount, int) or price.get('currency') != 'usd' or interval not in {'month', 'year'}:
        return None
    count = price.get('intervalCount') or 1
    return f'${amount / 100:,.2f}/' + (interval if count == 1 else f'{count} {interval}s')


PLAN_LABELS = {'trial_monthly': 'Basic', 'starter_monthly': 'Starter',
               'pro_monthly': 'Pro', 'business_monthly': 'Business', 'early_access': 'Early Access'}


def trial_ends_without_renewal(info):
    end = _seconds(info.get('trialEnd'))
    cancel_at = _seconds(info.get('accessEndsAt'))
    return bool(info.get('cancelAtPeriodEnd') or (cancel_at and end and cancel_at <= end))


def trial_renewal_message(info, deadline):
    """Copy shared by all trial billing emails; use verified catalog rates only."""
    prefix = f'Your trial ends {deadline}. '
    suffix = ' Manage or cancel your subscription from My Account.'
    if trial_ends_without_renewal(info):
        return prefix + 'Your subscription is scheduled to end without renewal.' + suffix
    if not info.get('billingScheduleKnown'):
        return prefix + 'Review your upcoming plan and charge in the secure billing portal.' + suffix
    upcoming = info.get('scheduledPlanChange') or {}
    at_trial_end = bool(upcoming and _seconds(upcoming.get('effectiveAt')) <= _seconds(info.get('trialEnd')))
    price = upcoming if at_trial_end else info.get('currentRecurringPrice') or {}
    name = PLAN_LABELS.get(price.get('tier'))
    rate = recurring_label(price)
    if not rate or not name:
        return prefix + 'Review your upcoming plan and charge in the secure billing portal.' + suffix
    if at_trial_end:
        return prefix + f'Your scheduled {name} subscription has a recurring rate of {rate} plus applicable tax. Stripe will attempt payment at trial end unless canceled beforehand. Your trial allowances remain available until then. Review the final amount in the secure billing portal.' + suffix
    return prefix + f'Your {name} subscription has a recurring rate of {rate} plus applicable tax. Stripe will attempt payment at trial end unless canceled beforehand. Review the final amount in the secure billing portal.' + suffix
