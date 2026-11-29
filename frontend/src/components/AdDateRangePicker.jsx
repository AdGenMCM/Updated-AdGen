import React, { useEffect, useState } from "react";
import { AD_DATE_OPTIONS, isCustomRange, localToday, customRangeError } from "./adDateRanges";
import "./AdDateRangePicker.css";

export default function AdDateRangePicker({ value, onChange, disabled, onPendingChange, label = "Date range" }) {
  const [customOpen, setCustomOpen] = useState(isCustomRange(value));
  const [start, setStart] = useState(isCustomRange(value) ? value.split(":")[0] : "");
  const [end, setEnd] = useState(isCustomRange(value) ? value.split(":")[1] : "");
  useEffect(() => {
    setCustomOpen(isCustomRange(value));
    if (isCustomRange(value)) { const [a,b] = value.split(":"); setStart(a); setEnd(b); }
  }, [value]);
  const error = customRangeError(start, end);
  const pending = customOpen && (!!error || `${start}:${end}` !== value);
  useEffect(() => { onPendingChange?.(pending); }, [pending, onPendingChange]);
  return <div className="adr-picker">
    <label><span>{label}</span><select value={customOpen ? "CUSTOM" : value} disabled={disabled} onChange={event => {
      const next = event.target.value;
      if (next === "CUSTOM") setCustomOpen(true);
      else { setCustomOpen(false); onChange(next); }
    }}>
      {AD_DATE_OPTIONS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      <option value="CUSTOM">Custom range</option>
    </select></label>
    {customOpen && <div className="adr-custom">
      <div className="adr-dates">
        <label><span>Start date</span><input type="date" value={start} max={end || localToday()} disabled={disabled} onChange={event => setStart(event.target.value)} /></label>
        <label><span>End date</span><input type="date" value={end} min={start || undefined} max={localToday()} disabled={disabled} onChange={event => setEnd(event.target.value)} /></label>
      </div>
      <small>{start && end && error ? error : "Up to 90 consecutive days. Apply to use these dates."}</small>
      <button type="button" disabled={disabled || !!error || !pending} onClick={() => onChange(`${start}:${end}`)}>Apply dates</button>
    </div>}
  </div>;
}
