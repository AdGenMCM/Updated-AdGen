import assert from 'node:assert/strict';
import fs from 'node:fs';
const source=fs.readFileSync(new URL('../src/utils/planAccess.js', import.meta.url),'utf8');
const {planAccess,trialRemainingLabel}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const now=1000;const t={tier:'pro_monthly',status:'trialing',isProTrial:true,trialPaid:false,trialEnd:2000,subscriptionId:'sub_1'};
const cases=[
 ['new account',{},'free','inactive',false],
 ['free', {tier:'free',subscriptionStatus:'active'},'free','active',false],
 ['Basic legacy',{stripe:{tier:'trial_monthly',status:'active'}},'trial_monthly','active',false],
 ['Starter',{stripe:{tier:'starter_monthly',status:'active'}},'starter_monthly','active',false],
 ['live trial',{stripe:t},'pro_monthly','trialing',true],
 ['cancel scheduled',{stripe:{...t,cancelAtPeriodEnd:true}},'pro_monthly','trialing',true],
 ['expired',{stripe:{...t,trialEnd:now},tier:'pro_monthly'},'free','active',false],
 ['no payment',{stripe:{...t,status:'active'}},'free','active',false],
 ['failed payment',{stripe:{...t,status:'past_due'}},'free','active',false],
 ['canceled',{stripe:{...t,status:'inactive',rawStatus:'canceled'}},'free','active',false],
 ['converted',{stripe:{...t,status:'active',trialPaid:true}},'pro_monthly','active',false],
 ['paid business',{stripe:{tier:'business_monthly',status:'active'}},'business_monthly','active',false],
 ['paid canceled',{stripe:{subscriptionId:'sub_2',tier:'pro_monthly',status:'inactive'},tier:'pro_monthly'},'free','active',false],
];
for(const [name,data,tier,status,trialing] of cases){assert.deepEqual(planAccess(data,now),{tier,status,trialing},name);}
assert.equal(trialRemainingLabel(now,now),'Trial ended');
assert.equal(trialRemainingLabel(now+86400,now),'1d 0h remaining');
console.log(`${cases.length+2} access/countdown assertions passed`);
