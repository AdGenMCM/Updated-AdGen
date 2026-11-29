"""Offline policy tests; does not initialize Stripe, Firebase or Resend."""
import importlib.util
from pathlib import Path
import unittest
from types import ModuleType
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

schedule = load('phase3_schedule', 'email_engine/pro_trial_schedule.py')
D = schedule.DAY
START = 1800000000
END = START+10*D
TRIAL = dict(isProTrial=True, trialStart=START, trialEnd=END, status='trialing', rawStatus='trialing', trialPaid=False)
class TestTrialSchedule(unittest.TestCase):
    def check(self, age, expected, **changes):
        self.assertEqual(schedule.select_trial_message(dict(TRIAL, **changes), START+age*D), expected)
    def test_welcome(self): self.check(0.5, 'pro_trial_welcome')
    def test_day3(self): self.check(2.5, 'pro_trial_day3')
    def test_day3_activated(self): self.assertIsNone(schedule.select_trial_message(TRIAL, START+3*D, analyzed=True))
    def test_day7(self): self.check(7, 'pro_trial_day7')
    def test_day9(self): self.check(9, 'pro_trial_day9')
    def test_cancel_scheduled(self): self.check(9, None, cancelAtPeriodEnd=True)
    def test_schedule_cancel_at_trial_end(self): self.check(9, None, accessEndsAt=END)
    def test_expired_unpaid(self): self.check(10, None)
    def test_canceled(self): self.check(10, 'pro_trial_canceled', rawStatus='canceled', status='inactive')
    def test_paid(self): self.check(10, 'pro_trial_converted', trialPaid=True, status='active', rawStatus='active')
    def test_failed(self): self.check(10, 'pro_trial_payment_failed', rawStatus='past_due', status='past_due')
    def test_old_trial(self): self.check(18, None, trialPaid=True, status='active', rawStatus='active')
    def test_regular_pro(self): self.check(7, None, isProTrial=False)

class TestMilestones(unittest.TestCase):
    def setUp(self):
        self.events=[]
        pkg=ModuleType('phase3_fake'); pkg.__path__=[]
        service=ModuleType('phase3_fake.event_service')
        service.track_event=lambda db,uid,name,**kwargs: self.events.append((name,kwargs))
        self.patch=patch.dict(sys.modules,{'phase3_fake':pkg,'phase3_fake.event_service':service}); self.patch.start()
        self.mod=load('phase3_fake.trial_events','customer_intelligence/trial_events.py')
    def tearDown(self): self.patch.stop()
    def test_zero_not_purchase(self):
        self.mod.subscription_milestones(None,'uid',dict(TRIAL,subscriptionId='sub',trialPaid=True,trialPaidInvoiceId='in'),dict(id='in',status='paid',amount_paid=0))
        self.assertEqual([e[0] for e in self.events],['trial_started'])
    def test_positive_paid_conversion(self):
        self.mod.subscription_milestones(None,'uid',dict(TRIAL,subscriptionId='sub',trialPaid=True,trialPaidInvoiceId='in'),dict(id='in',status='paid',amount_paid=7999,currency='usd'))
        self.assertEqual([e[0] for e in self.events],['trial_started','trial_converted','purchase_completed'])
        self.assertEqual(self.events[-1][1]['metadata']['value'],79.99)
    def test_starter_paid_conversion(self):
        self.mod.subscription_milestones(None,'uid',dict(TRIAL,subscriptionId='sub',trialPaid=True,trialPaidInvoiceId='in',tier='starter_monthly',trialPaidTier='starter_monthly'),dict(id='in',status='paid',amount_paid=3499,currency='usd'))
        self.assertEqual([e[0] for e in self.events],['trial_started','trial_converted','purchase_completed'])
        self.assertEqual(self.events[0][1]['metadata']['tier'],'pro_monthly')
        self.assertEqual(self.events[-1][1]['metadata']['tier'],'starter_monthly')
        self.assertEqual(self.events[-1][1]['metadata']['value'],34.99)
    def test_other_invoice_not_conversion(self):
        self.mod.subscription_milestones(None,'uid',dict(TRIAL,subscriptionId='sub',trialPaid=True,trialPaidInvoiceId='in'),dict(id='other',status='paid',amount_paid=7999))
        self.assertEqual(len(self.events),1)
    def test_canceled(self):
        self.mod.subscription_milestones(None,'uid',dict(TRIAL,subscriptionId='sub',rawStatus='canceled'))
        self.assertEqual([e[0] for e in self.events],['trial_started','trial_canceled'])
    def test_stable_unique_keys(self):
        m=self.mod.milestone_id
        self.assertEqual(m('a','trial_started','sub'),m('a','trial_started','sub'))
        self.assertNotEqual(m('a','trial_started','sub'),m('b','trial_started','sub'))
        self.assertNotEqual(m('a','trial_started','sub'),m('a','trial_converted','sub'))

if __name__ == '__main__': unittest.main()
