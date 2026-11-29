import unittest
from billing_schedule import project_billing, trial_renewal_message, paid_invoice_tier
from trial_policy import subscription_access, trial_phase

NOW = 100
END = 200
PRICES = {key: {'id': key, 'unit_amount': amount, 'currency': 'usd',
                 'recurring': {'interval': 'month', 'interval_count': 1}}
          for key, amount in [('pro', 7999), ('starter', 3499), ('basic', 999), ('business', 19999)]}
TIERS = {'pro': 'pro_monthly', 'starter': 'starter_monthly', 'basic': 'trial_monthly', 'business': 'business_monthly'}


def subscription(key='pro', status='trialing', **kw):
    return {'id': 'sub', 'status': status, 'trial_end': END, 'metadata': {'adgen_pro_trial': '1'} if status == 'trialing' else {},
            'items': {'data': [{'price': PRICES[key], 'quantity': 1}]}, **kw}


def schedule(old='pro', new='starter', **kw):
    return {'subscription': 'sub', 'status': 'active', 'current_phase': {'start_date': 50, 'end_date': END},
            'phases': [{'start_date': 50, 'end_date': END, 'items': [{'price': old}]},
                       {'start_date': END, 'end_date': 300, 'items': [{'price': new}]}], **kw}


class BillingScheduleTests(unittest.TestCase):
    def project(self, sub, sched=None):
        return project_billing(sub, TIERS[sub['items']['data'][0]['price']['id']], END, TIERS.get,
                               lambda _: sched, PRICES.__getitem__, NOW)

    def trial_info(self, projection):
        return {**projection, 'trialEnd': END}

    def test_trial_downgrade_is_display_only(self):
        sub = subscription(schedule='sched')
        result = self.project(sub, schedule())
        self.assertTrue(result['billingScheduleKnown'])
        self.assertEqual(result['scheduledPlanChange']['tier'], 'starter_monthly')
        self.assertEqual(result['scheduledPlanChange']['amountMinor'], 3499)
        self.assertEqual(result['scheduledPlanChange']['effectiveAt'], END)
        self.assertEqual(subscription_access(sub, 'pro_monthly', False, NOW), ('trialing', 'pro_monthly'))
        self.assertIn('$34.99/month', trial_renewal_message(self.trial_info(result), 'December 8'))
        self.assertNotIn('$79.99', trial_renewal_message(self.trial_info(result), 'December 8'))

    def test_no_schedule_ordinary_trial(self):
        result = self.project(subscription())
        self.assertIsNone(result['scheduledPlanChange'])
        self.assertIn('$79.99/month', trial_renewal_message(self.trial_info(result), 'December 8'))

    def test_schedule_removed_clears_projection(self):
        self.assertIsNotNone(self.project(subscription(schedule='sched'), schedule())['scheduledPlanChange'])
        result = self.project(subscription())
        self.assertIsNone(result['scheduledPlanChange'])
        self.assertIsNone(result['subscriptionScheduleId'])

    def test_paid_downgrades(self):
        for source, dest in [('business', 'pro'), ('pro', 'starter'), ('starter', 'basic')]:
            sub = subscription(source, 'active', schedule='sched')
            result = self.project(sub, schedule(source, dest))
            self.assertEqual(result['scheduledPlanChange']['tier'], TIERS[dest])
            self.assertEqual(subscription_access(sub, TIERS[source], False, NOW), ('active', TIERS[source]))

    def test_cancellation_overrides_change(self):
        result = self.project(subscription(schedule='sched', cancel_at_period_end=True), schedule())
        self.assertIsNone(result['scheduledPlanChange'])
        self.assertEqual(result['accessEndsAt'], END)
        message = trial_renewal_message(self.trial_info(result), 'December 8')
        self.assertIn('without renewal', message)
        self.assertNotIn('$', message)

    def test_cancel_at_explicit(self):
        result = self.project(subscription(cancel_at=END))
        self.assertEqual(result['accessEndsAt'], END)
        self.assertIn('without renewal', trial_renewal_message(self.trial_info(result), 'December 8'))

    def test_schedule_end_behavior_cancel(self):
        result = self.project(subscription(schedule='sched'), schedule(end_behavior='cancel'))
        self.assertEqual(result['accessEndsAt'], 300)
        self.assertEqual(result['scheduledPlanChange']['effectiveAt'], END)

    def test_unknown_schedule_does_not_guess_price(self):
        result = self.project(subscription(schedule='sched'), schedule(new='unknown'))
        self.assertFalse(result['billingScheduleKnown'])
        self.assertNotIn('$79.99', trial_renewal_message(self.trial_info(result), 'December 8'))

    def test_stale_schedule_does_not_guess_price(self):
        sched = schedule(); sched['subscription'] = 'different'
        result = self.project(subscription(schedule='sched'), sched)
        self.assertFalse(result['billingScheduleKnown'])
        self.assertIsNone(result['scheduledPlanChange'])

    def test_unmapped_legacy_display_safe(self):
        sub = subscription(); sub['items']['data'][0]['price'] = {'id': 'unknown'}
        result = project_billing(sub, None, END, TIERS.get, lambda _: None, PRICES.__getitem__, NOW)
        self.assertFalse(result['billingScheduleKnown'])
        self.assertIsNone(result['currentRecurringPrice'])

    def test_same_price_phase_is_not_a_downgrade(self):
        self.assertIsNone(self.project(subscription(schedule='sched'), schedule(new='pro'))['scheduledPlanChange'])

    def test_later_change_not_first_trial_payment(self):
        sched = schedule(); sched['phases'][1]['start_date'] = 250
        result = self.project(subscription(schedule='sched'), sched)
        self.assertIn('$79.99/month', trial_renewal_message(self.trial_info(result), 'December 8'))

    def test_transition_requires_confirmed_payment(self):
        sub = subscription('starter', 'active'); sub['metadata'] = {'adgen_pro_trial': '1'}
        self.assertEqual(subscription_access(sub, 'starter_monthly', False, END), ('inactive', 'free'))
        self.assertEqual(subscription_access(sub, 'starter_monthly', True, END), ('active', 'starter_monthly'))
        self.assertEqual(trial_phase({'isProTrial': True, 'trialPaid': True, 'tier': 'starter_monthly', 'status': 'active'}, END), 'converted')
        self.assertIsNone(self.project(sub)['scheduledPlanChange'])

    def test_failed_payment_starter_conversion(self):
        sub = subscription('starter', 'past_due'); sub['metadata'] = {'adgen_pro_trial': '1'}
        self.assertEqual(subscription_access(sub, 'starter_monthly', False, END), ('past_due', 'free'))

    def test_invoice_actual_plan_basil(self):
        invoice = {'lines': {'data': [{'pricing': {'price_details': {'price': 'starter'}}}]}}
        self.assertEqual(paid_invoice_tier(invoice, TIERS.get), 'starter_monthly')

    def test_invoice_ignores_proration(self):
        invoice = {'lines': {'data': [{'price': {'id': 'pro'}, 'proration': True}, {'price': {'id': 'starter'}}]}}
        self.assertEqual(paid_invoice_tier(invoice, TIERS.get), 'starter_monthly')


if __name__ == '__main__': unittest.main()
