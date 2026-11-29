export const reconnectMessage = (platform) =>
  `Your ${platform} authorization has expired or is no longer valid. Reconnect your account to continue.`;

export function integrationError(platform, status, detail) {
  const raw = typeof detail === "string" ? detail : detail?.error?.message || detail?.message || "";
  const providerCode = detail?.error?.code;
  const codes = (detail?.error?.details || []).flatMap?.(item =>
    (item?.errors || []).flatMap(e => Object.values(e?.errorCode || {}))) || [];
  if ((platform === "Meta Ads" && [190, 102].includes(Number(providerCode))) ||
      /session has expired|error validating access token|invalid_grant|authorization has expired|oauth_token_(expired|invalid|revoked)/i.test(raw) ||
      codes.some(code => /OAUTH_TOKEN_(EXPIRED|INVALID|REVOKED)/.test(code))) {
    return reconnectMessage(platform);
  }
  if (status === 401) return "Your ADGen session has expired. Sign in again and retry.";
  if (status === 429 || /temporarily limiting requests/i.test(raw)) {
    return `${platform} is temporarily limiting requests. Wait a few minutes and try refreshing again.`;
  }
  // Preserve explicit product restrictions and safe, actionable backend messages.
  if (/^Starter supports |^An active subscription is required\.|^Choose (a |an )|^Connect Google Ads or Meta Ads|^Invalid (Google Ads customer|Meta ad account) ID|^Unsupported .* date range|^Start date must |^End date must |^Choose a custom date range |^Choose a more recent Google Ads date range\.|^Choose valid calendar dates\.|^Choose a valid start and end date |^Access to the selected |^Your .* authorization has expired|^We could not refresh |^(Google|Meta) Ads could not retrieve the selected dates\.|^Google Ads authorization could not be refreshed|^(Google|Meta) Ads is temporarily unavailable/i.test(raw)) return raw;
  if (/not connected|credentials are unavailable/i.test(raw)) return `Connect ${platform} before refreshing your data.`;
  if (status === 402) return "Your plan does not include this feature. Review your subscription in My Account.";
  if (status === 403) return `Access to this ${platform} account or feature is restricted. Check your account permissions and ADGen plan.`;
  return `We could not complete your ${platform} request right now. Try again shortly. If the problem continues, contact ADGen support.`;
}
