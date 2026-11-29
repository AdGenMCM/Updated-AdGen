import { useEffect, useState } from "react";
import { getProTrialEligibility } from "../api/payments";
export default function useProTrialEligibility(user, profileLoading, stripe) {
  const [result, setResult] = useState({ uid: null, eligible: false, loading: true });
  const uid = user?.uid;
  const blocked = !!(stripe?.proTrialUsed || stripe?.subscriptionId);
  useEffect(() => {
    let alive = true;
    if (!user || profileLoading || blocked) {
      setResult({ uid, eligible: false, loading: !!profileLoading });
      return undefined;
    }
    setResult({ uid, eligible: false, loading: true });
    (async () => {
      try {
        const data = await getProTrialEligibility(await user.getIdToken());
        if (alive) setResult({ uid, eligible: data?.eligible === true, loading: false });
      } catch {
        if (alive) setResult({ uid, eligible: false, loading: false });
      }
    })();
    return () => { alive = false; };
  }, [user, uid, profileLoading, blocked]);
  return { eligible: !blocked && result.uid === uid && result.eligible && !profileLoading, loading: !!user && !blocked && (profileLoading || result.uid !== uid || result.loading) };
}
