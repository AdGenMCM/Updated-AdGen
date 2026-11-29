// Presentation only. No network requests, quota updates or assessment generation.
export const PAGE_SIZE = 10;
export const REVIEW_FILTERS = [
  ["active", "Active campaigns"], ["all", "All campaigns"],
  ["priority", "Priority"], ["attention", "Needs attention"],
  ["opportunity", "Opportunity"], ["healthy", "Healthy"],
  ["learning", "Still learning"], ["historical", "Paused / ended"],
  ["paused", "Paused"], ["ended", "Ended"],
];
const ORDER = ["priority", "attention", "opportunity", "healthy", "learning", "paused", "ended"];
const CONFIDENCE = ["high", "medium", "low"];
const rank = (list, value) => list.includes(value) ? list.indexOf(value) : list.length;
export const isHistorical = (item) => item.isActive === false || ["paused", "ended"].includes(item.status);
function sortAssessments(items) {
  return [...items].sort((a, b) => Number(isHistorical(a)) - Number(isHistorical(b)) ||
    rank(ORDER, a.status) - rank(ORDER, b.status) || rank(CONFIDENCE, a.confidence) - rank(CONFIDENCE, b.confidence) ||
    String(a.campaignName || "").localeCompare(String(b.campaignName || "")));
}
export function filterCampaigns(items, { search = "", status = "active", platform = "all" } = {}) {
  const query = search.trim().toLowerCase();
  return sortAssessments(items.filter((item) => {
    const historical = isHistorical(item);
    const statusMatch = status === "all" || (status === "active" ? !historical : status === "historical" ? historical : item.status === status);
    return statusMatch && (platform === "all" || item.platform === platform) && String(item.campaignName || "").toLowerCase().includes(query);
  }));
}
export function paginateCampaigns(items, requestedPage = 1) {
  const pageCount = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const page = Math.min(pageCount, Math.max(1, Math.floor(Number(requestedPage) || 1)));
  const start = (page - 1) * PAGE_SIZE;
  const end = Math.min(start + PAGE_SIZE, items.length);
  return { page, pageCount, start, end, total: items.length, items: items.slice(start, end) };
}
export function buildPriorities(top, assessments, findings) {
  const active = sortAssessments(assessments.filter((item) => !isHistorical(item)));
  const byId = new Map(findings.map((finding) => [finding.id, finding]));
  const result = [];
  const used = new Set();
  if (top?.title || top?.action) {
    const topFinding = byId.get(top.findingId);
    const matched = active.find((item) => top.findingId && (item.findingIds || []).includes(top.findingId)) ||
      active.find((item) => topFinding && item.platform === topFinding.platform && String(item.campaignId) === String(topFinding.campaignId)) ||
      active.find((item) => item.campaignName === top.campaignName && item.platformLabel === top.platformLabel);
    // Keep the engine's recommendation, including its no-action fallback. Do not
    // turn inactive campaigns into new actionable priorities.
    result.push({ ...top, assessmentId: matched?.id, key: "engine-top" });
    if (matched) used.add(matched.id);
  }
  for (const item of active) {
    if (result.length >= 3) break;
    if (used.has(item.id) || !["priority", "attention", "opportunity"].includes(item.status) || !item.recommendedAction) continue;
    const primaryId = (item.findingIds || [])[0];
    const findingId = byId.has(primaryId) ? primaryId : undefined;
    result.push({ key: item.id, assessmentId: item.id, findingId, campaignName: item.campaignName,
      platformLabel: item.platformLabel, title: item.headline, action: item.recommendedAction,
      why: item.whyThisAction, watchNext: item.watchNext, actionLevel: item.actionLevel, confidence: item.confidence });
    used.add(item.id);
  }
  return result;
}
