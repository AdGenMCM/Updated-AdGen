import unittest
from trial_policy import TRIAL_LIMITS, TRIAL_MARKER, trial_phase, subscription_access, is_positive_paid_invoice
from plan_config import get_plan_config, get_limit

class TrialPolicyTest(unittest.TestCase):
    def test_trial_stays_pro_with_limited_period(self):
        sub = {'status':'trialing','trial_end':200,'metadata':{TRIAL_MARKER:'1'}}
        self.assertEqual(subscription_access(sub,'pro_monthly',False,100),('trialing','pro_monthly'))
        self.assertEqual(trial_phase({'status':'trialing','tier':'pro_monthly','trialEnd':200},100),'trialing')
        self.assertEqual(TRIAL_LIMITS,{'images':5,'video_credits':1,'optimizer_runs':3,'campaign_analyses':10,'brand_kits':1,'storage_bytes':2*1024**3})
    def test_expiry_at_boundary(self):
        self.assertEqual(subscription_access({'status':'trialing','trial_end':200},'pro_monthly',False,200),('inactive','free'))
        self.assertEqual(trial_phase({'status':'trialing','tier':'pro_monthly','trialEnd':200},200),'awaiting_payment')
    def test_conversion_needs_paid_invoice(self):
        sub={'status':'active','metadata':{TRIAL_MARKER:'1'}}
        self.assertEqual(subscription_access(sub,'pro_monthly',False),('inactive','free'))
        self.assertEqual(subscription_access(sub,'pro_monthly',True),('active','pro_monthly'))
    def test_zero_and_unpaid_invoices(self):
        self.assertFalse(is_positive_paid_invoice({'status':'paid','amount_paid':0,'billing_reason':'subscription_create'}))
        self.assertFalse(is_positive_paid_invoice({'status':'open','amount_paid':7999,'billing_reason':'subscription_cycle'}))
        self.assertTrue(is_positive_paid_invoice({'status':'paid','amount_paid':7999,'billing_reason':'subscription_cycle'}))
    def test_failed_and_canceled(self):
        sub={'status':'past_due','metadata':{TRIAL_MARKER:'1'}}
        self.assertEqual(subscription_access(sub,'pro_monthly',False),('past_due','free'))
        sub['status']='canceled'
        self.assertEqual(subscription_access(sub,'pro_monthly',False),('inactive','free'))
    def test_paid_renewal_and_ordinary_plans(self):
        self.assertEqual(subscription_access({'status':'past_due','metadata':{TRIAL_MARKER:'1'}},'pro_monthly',True),('past_due','pro_monthly'))
        self.assertEqual(subscription_access({'status':'active'},'starter_monthly',False),('active','starter_monthly'))
        self.assertEqual(subscription_access({'status':'active'},None,False),('inactive','free'))
    def test_existing_limits(self):
        for tier, expected in [('trial_monthly',(10,3,0,1)),('starter_monthly',(40,6,10,1)),('pro_monthly',(100,14,20,3)),('business_monthly',(250,32,75,10))]:
            self.assertEqual(tuple(get_limit(tier,r) for r in ('images','video_credits','optimizer_runs','brand_kits')),expected)
        self.assertEqual(get_plan_config('trial_monthly')['label'],'Basic')

if __name__=='__main__': unittest.main()
