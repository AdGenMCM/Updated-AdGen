export const AD_DATE_OPTIONS = [
  ["TODAY", "Today"], ["YESTERDAY", "Yesterday"],
  ["LAST_7_DAYS", "Last 7 days"], ["LAST_14_DAYS", "Last 14 days"],
  ["LAST_30_DAYS", "Last 30 days"], ["LAST_90_DAYS", "Last 90 days"],
  ["THIS_MONTH", "This month"], ["LAST_MONTH", "Last month"],
  ["MAXIMUM", "Maximum available"],
];
export const isCustomRange = value => /^\d{4}-\d{2}-\d{2}:\d{4}-\d{2}-\d{2}$/.test(value || "");
export const dateRangeLabel = value => isCustomRange(value) ? value.split(":").join(" – ") : (AD_DATE_OPTIONS.find(([key]) => key === value)?.[1] || "Not synced yet");
export function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
export function customRangeError(start, end, today = localToday()) {
  const valid = value => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
  if (!valid(start) || !valid(end)) return "Choose a valid start and end date.";
  if (start > end) return "Start date must be on or before end date.";
  if (end > today) return "End date must not be in the future.";
  if ((Date.parse(end) - Date.parse(start)) / 86400000 + 1 > 90) return "Choose a custom date range of 90 days or less.";
  return "";
}
