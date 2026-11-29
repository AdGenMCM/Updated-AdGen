"""Server-confirmed acquisition milestones; no client-supplied billing facts."""
from hashlib import sha256
from .event_service import track_event


def milestone_id(uid, name, scope='first'):
    return 'acquisition:' + sha256(f'{uid}|{name}|{scope}'.encode()).hexdigest()


def milestone(db, uid, name, *, scope='first', metadata=None):
    return track_event(db, uid, name, event_id=milestone_id(uid, name, scope),
                       metadata=metadata or {}, source='backend')


def subscription_milestones(db, uid, info, invoice=None):
    if not info.get('isProTrial'):
        return
    sub = info.get('subscriptionId')
    if not sub:
        return
    meta = {'subscriptionId': sub, 'tier': 'pro_monthly',
            'trialStart': info.get('trialStart'), 'trialEnd': info.get('trialEnd')}
    if info.get('trialStart'):
        milestone(db, uid, 'trial_started', scope=sub, metadata=meta)
    if info.get('trialPaid') and info.get('trialPaidInvoiceId') and invoice:
        if invoice.get('id') != info['trialPaidInvoiceId']:
            return
        amount = int(invoice.get('amount_paid') or 0)
        if amount <= 0 or invoice.get('status') != 'paid':
            return
        meta = {**meta, 'tier': info.get('trialPaidTier') or info.get('tier') or 'pro_monthly',
                'invoiceId': invoice['id'], 'value': amount / 100,
                'currency': str(invoice.get('currency') or 'usd').upper()}
        milestone(db, uid, 'trial_converted', scope=sub, metadata=meta)
        milestone(db, uid, 'purchase_completed', scope=sub, metadata=meta)
    elif not info.get('trialPaid') and info.get('rawStatus') in {'canceled', 'incomplete_expired'}:
        milestone(db, uid, 'trial_canceled', scope=sub, metadata=meta)
