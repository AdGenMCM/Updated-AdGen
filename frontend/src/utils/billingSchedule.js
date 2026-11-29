// Billing display only. The Stripe subscription, not a scheduled price, grants access.
const PLAN_LABELS = {
  trial_monthly: "Basic", starter_monthly: "Starter", pro_monthly: "Pro",
  business_monthly: "Business", early_access: "Early Access",
};
export function billingPlanLabel(tier) {
  return PLAN_LABELS[tier] || "Your subscription";
}
export function billingRate(price) {
  if (!price || price.amountMinor == null || !Number.isFinite(price.amountMinor) ||
      price.currency !== "usd" || !["month", "year"].includes(price.interval)) return "";
  const count = price.intervalCount || 1;
  return `${new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"}).format(price.amountMinor / 100)}/${count === 1 ? price.interval : `${count} ${price.interval}s`}`;
}
export function scheduledChange(stripe, now = Date.now() / 1000) {
  const change = stripe?.scheduledPlanChange;
  if (!stripe?.billingScheduleKnown || !change?.tier || !PLAN_LABELS[change.tier] ||
      !(Number(change.effectiveAt) > now) ||
      (Number(stripe?.accessEndsAt) > 0 && Number(stripe.accessEndsAt) <= Number(change.effectiveAt))) return null;
  return change;
}
export function trialEndsWithoutRenewal(stripe) {
  return Boolean(stripe?.cancelAtPeriodEnd || (Number(stripe?.accessEndsAt) > 0 &&
    Number(stripe?.trialEnd) > 0 && Number(stripe.accessEndsAt) <= Number(stripe.trialEnd)));
}
export function trialBillingCopy(stripe, now = Date.now() / 1000) {
  if (trialEndsWithoutRenewal(stripe)) return "Your trial is scheduled to end without renewal. Your workspace will return to Free.";
  const change = scheduledChange(stripe, now);
  const atTrialEnd = change && Number(change.effectiveAt) <= Number(stripe?.trialEnd);
  const price = atTrialEnd ? change : stripe?.currentRecurringPrice;
  const rate = stripe?.billingScheduleKnown ? billingRate(price) : "";
  if (!rate) return "Your trial remains available until it ends. Open the secure billing portal to review your upcoming plan and payment before renewal.";
  const name = billingPlanLabel(price.tier);
  return `${atTrialEnd ? `Your scheduled ${name} plan` : `Your ${name} plan`} has a recurring rate of ${rate} plus applicable tax. Stripe will attempt payment after the trial ends unless you cancel beforehand. Paid ${name} limits unlock after successful payment. Review your final charge in the secure billing portal.`;
}
