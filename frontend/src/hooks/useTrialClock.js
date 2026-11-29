import { useEffect, useState } from "react";
// Update only while a trial is live. Check immediately on mount or billing change.
export default function useTrialClock(stripe) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  const end = Number(stripe?.trialEnd || 0);
  const trialing = stripe?.status === "trialing";
  useEffect(() => {
    setNow(Date.now() / 1000);
    if (!trialing || end <= Date.now() / 1000) return undefined;
    const interval = window.setInterval(() => setNow(Date.now() / 1000), 30000);
    const expiry = window.setTimeout(() => setNow(Date.now() / 1000), Math.min(2147483647, Math.max(0, end * 1000 - Date.now() + 100)));
    return () => { window.clearInterval(interval); window.clearTimeout(expiry); };
  }, [end, trialing]);
  return now;
}
