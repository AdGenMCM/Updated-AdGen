// Presentation/route helper only; backend remains authoritative.
export function planAccess(data = {}, now = Date.now() / 1000) {
  const stripe = data?.stripe || {};
  const status = String(stripe.status || "").toLowerCase();
  const trialOrigin = stripe.isProTrial === true || status === "trialing";
  if (trialOrigin && !(stripe.trialPaid === true && ["active", "past_due"].includes(status))) {
    const live = status === "trialing" && stripe.tier === "pro_monthly" && Number(stripe.trialEnd) > now;
    return { tier: live ? "pro_monthly" : "free", status: live ? "trialing" : "active", trialing: live };
  }
  if (stripe.tier && ["active", "trialing", "past_due"].includes(status)) return { tier: stripe.tier, status, trialing: false };
  if (stripe.subscriptionId && ["inactive", "canceled", "unpaid", "incomplete_expired"].includes(status)) return { tier: "free", status: "active", trialing: false };
  return { tier: data?.tier || "free", status: data?.subscriptionStatus || "inactive", trialing: false };
}
export function trialEndLabel(end) {
  return Number(end) > 0 ? new Date(Number(end) * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—";
}
export function trialRemainingLabel(end, now = Date.now() / 1000) {
  const remaining = Math.max(0, Number(end || 0) - now);
  if (!remaining) return "Trial ended";
  const totalHours = Math.ceil(remaining / 3600);
  const days = Math.floor(totalHours / 24);
  const hours = totalHours % 24;
  return days ? `${days}d ${hours}h remaining` : `${Math.max(1, hours)}h remaining`;
}
