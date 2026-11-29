import useTrialClock from "../hooks/useTrialClock";
import { planAccess } from "../utils/planAccess";
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import {
  doc,
  getDoc,
  getFirestore,
} from "firebase/firestore";

import { useAuth } from "../AuthProvider";
import { getIdTokenResult } from "firebase/auth";
import { auth } from "../firebaseConfig";
import { claimCreditPurchase } from "../api/payments";

const db = getFirestore();
const WorkspaceContext = createContext(null);

function getBrandKitStatus(brandKit) {
  if (!brandKit) {
    return {
      percent: 0,
      label: "Not Started",
      description: "Set up your logo, colors, and brand defaults.",
      missing: [
        "Logo",
        "Brand name",
        "Website",
        "Brand colors",
        "Brand fonts",
        "Brand voice",
      ],
      checks: {},
    };
  }

  const hasLogo = Boolean(brandKit.logoUrl);
  const hasBrandName = Boolean(brandKit.brandName);
  const hasWebsite = Boolean(brandKit.websiteUrl);

  const hasColors =
    Boolean(brandKit.colorEnabled?.primary) ||
    Boolean(brandKit.colorEnabled?.secondary) ||
    Boolean(brandKit.colorEnabled?.accent);

  const hasFonts =
    Boolean(brandKit.fontEnabled?.headline) ||
    Boolean(brandKit.fontEnabled?.body) ||
    Boolean(brandKit.fontEnabled?.cta);

  const hasVoice =
    Boolean(brandKit.voice) ||
    Boolean(brandKit.brandPersonality) ||
    Boolean(brandKit.brandDna);

  const checks = [
    hasLogo,
    hasBrandName,
    hasWebsite,
    hasColors,
    hasFonts,
    hasVoice,
  ];

  const missing = [];

  if (!hasLogo) missing.push("Logo");
  if (!hasBrandName) missing.push("Brand name");
  if (!hasWebsite) missing.push("Website");
  if (!hasColors) missing.push("Brand colors");
  if (!hasFonts) missing.push("Brand fonts");
  if (!hasVoice) missing.push("Brand voice");

  const complete = checks.filter(Boolean).length;
  const percent = Math.round(
    (complete / checks.length) * 100
  );

  let label = "Needs Setup";

  if (percent >= 85) {
    label = "Excellent";
  } else if (percent >= 60) {
    label = "Ready";
  } else if (percent >= 35) {
    label = "In Progress";
  }

  return {
    percent,
    label,
    description: `${complete} of ${checks.length} key brand items completed.`,
    missing,
    checks: {
      hasLogo,
      hasBrandName,
      hasWebsite,
      hasColors,
      hasFonts,
      hasVoice,
    },
  };
}

async function safeJson(response, fallback = null) {
  if (!response?.ok) {
    return fallback;
  }

  try {
    return await response.json();
  } catch {
    return fallback;
  }
}

export function WorkspaceProvider({ children }) {
  const { currentUser, stripe, userDoc } = useAuth();

  const [usage, setUsage] = useState(null);
  const [entitlements, setEntitlements] = useState(null);
  const [videoUsage, setVideoUsage] = useState(null);
  const [optimizerUsage, setOptimizerUsage] = useState(null);
  const [storageUsage, setStorageUsage] = useState(null);
  const [recentCreatives, setRecentCreatives] = useState([]);
  const [customerIntelligence, setCustomerIntelligence] = useState(null);
  const [brandKitStatus, setBrandKitStatus] = useState(
    getBrandKitStatus(null)
  );
  const [loading, setLoading] = useState(false);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [isAdmin, setIsAdmin] = useState(false);

  const didFetchRef = useRef(false);
  const lastUserIdRef = useRef(null);
  const fetchInFlightRef = useRef(false);

  const apiBase = (
    process.env.REACT_APP_API_BASE_URL || ""
  ).trim();

    useEffect(() => {
  let cancelled = false;

  const loadAdminClaim = async () => {
    if (!currentUser) {
      if (!cancelled) {
        setIsAdmin(false);
      }
      return;
    }

    try {
      const tokenResult = await getIdTokenResult(
        currentUser,
        true
      );

      const adminAccess =
        tokenResult?.claims?.role === "admin";

      console.log(
        "[WorkspaceContext] adminAccess:",
        adminAccess
      );

      if (!cancelled) {
        setIsAdmin(adminAccess);
      }
    } catch (error) {
      console.error(
        "[WorkspaceContext] Failed to read admin claim:",
        error
      );

      if (!cancelled) {
        setIsAdmin(false);
      }
    }
  };

  loadAdminClaim();

  return () => {
    cancelled = true;
  };
}, [currentUser]);

  const tierLabels = useMemo(
    () => ({
      free: "Free",
      trial_monthly: "Basic",
      early_access: "Early Access",
      starter_monthly: "Starter",
      pro_monthly: "Pro",
      business_monthly: "Business",
    }),
    []
  );

  const trialClock = useTrialClock(stripe);
  const access = planAccess({ ...userDoc, stripe }, trialClock);
  const effectiveTier = access.tier;

  const planLabel = isAdmin
    ? "Admin"
    : access.trialing ? "Pro Trial" : tierLabels[effectiveTier] || effectiveTier;

  const fetchWorkspaceData = useCallback(
    async ({ force = false } = {}) => {
      if (!currentUser || !apiBase) {
        return;
      }

      if (fetchInFlightRef.current) {
        return;
      }

      if (
        !force &&
        didFetchRef.current &&
        lastUserIdRef.current === currentUser.uid
      ) {
        return;
      }

      didFetchRef.current = true;
      lastUserIdRef.current = currentUser.uid;
      fetchInFlightRef.current = true;

      setLoading(true);

      try {
        const user = auth.currentUser;

        if (!user) {
          return;
        }

        const token = await user.getIdToken();

        const requestOptions = {
          headers: {
            Authorization: `Bearer ${token}`,
          },
        };

        /*
         * Keep shared workspace requests lightweight.
         *
         * The Dashboard only needs a few recent creatives, so this
         * requests four of each kind instead of fifty of each kind.
         *
         * Library.jsx remains responsible for loading its complete
         * 50-item image and video history.
         */
        const [
          usageRes,
          videoRes,
          entitlementsRes,
          videoJobsRes,
          imageJobsRes,
          brandKitsRes,
          customerIntelligenceRes,
          userSnap,
        ] = await Promise.all([
          fetch(
            `${apiBase}/usage`,
            requestOptions
          ),

          fetch(
            `${apiBase}/video/usage`,
            requestOptions
          ),

          fetch(
            `${apiBase}/me/entitlements`,
            requestOptions
          ),

          fetch(
            `${apiBase}/video/jobs?limit=4`,
            requestOptions
          ),

          fetch(
            `${apiBase}/image/jobs?limit=4`,
            requestOptions
          ),

          fetch(
            `${apiBase}/brand-kits`,
            requestOptions
          ),

          fetch(
            `${apiBase}/customer-intelligence/next-best-action`,
            requestOptions
          ),

          getDoc(
            doc(
              db,
              "users",
              user.uid
            )
          ),
        ]);

        const [
          usageData,
          videoData,
          entitlementsData,
          videoJobsData,
          imageJobsData,
          brandKitsData,
          customerIntelligenceData,
        ] = await Promise.all([
          safeJson(usageRes, null),
          safeJson(videoRes, null),
          safeJson(entitlementsRes, null),
          safeJson(videoJobsRes, { items: [] }),
          safeJson(imageJobsRes, { items: [] }),
          safeJson(brandKitsRes, { items: [] }),
          safeJson(customerIntelligenceRes, null),
        ]);

        setUsage(usageData);
        setEntitlements(entitlementsData);
        setVideoUsage(videoData);
        setOptimizerUsage(
          entitlementsData?.usage?.optimizerRuns || null
        );
        setStorageUsage(
          entitlementsData?.usage?.storage || null
        );
        setCustomerIntelligence(customerIntelligenceData);

        const brandKitItems = Array.isArray(
          brandKitsData?.items
        )
          ? brandKitsData.items
          : [];

        const defaultKit =
          brandKitItems.find(
            (item) =>
              item.id ===
              brandKitsData?.defaultBrandKitId
          ) ||
          brandKitItems[0] ||
          userSnap.data()?.brandKit ||
          null;

        setBrandKitStatus(
          getBrandKitStatus(defaultKit)
        );

        const videoItems = Array.isArray(
          videoJobsData?.items
        )
          ? videoJobsData.items
          : [];

        const imageItems = Array.isArray(
          imageJobsData?.items
        )
          ? imageJobsData.items
          : [];

        const mappedVideos = videoItems.map((video) => ({
          kind: "video",
          id: video.id,
          title: video.productName
            ? `Video: ${video.productName}`
            : "Video Ad",
          status: video.status,
          createdAt: video.createdAt,
          thumb:
            video.thumbnailUrl ||
            video.finalVideoUrl ||
            null,
          url: video.finalVideoUrl || null,
        }));

        const mappedImages = imageItems.map((image) => ({
          kind: "image",
          id: image.id,
          title: image.productName
            ? `Image: ${image.productName}`
            : "Image Ad",
          status: image.status,
          createdAt: image.createdAt,
          thumb: image.imageUrl || null,
          url: image.imageUrl || null,
        }));

        const newestSuccessfulCreatives = [
          ...mappedVideos,
          ...mappedImages,
        ]
          .filter(
            (item) => item.status === "succeeded"
          )
          .sort(
            (a, b) =>
              (b.createdAt || 0) -
              (a.createdAt || 0)
          )
          .slice(0, 4);

        setRecentCreatives(
          newestSuccessfulCreatives
        );

        setLastUpdated(Date.now());
      } catch (error) {
        console.error(
          "Failed to load workspace data:",
          error
        );
      } finally {
        fetchInFlightRef.current = false;
        setLoading(false);
      }
    },
    [
      apiBase,
      currentUser,
    ]
  );

  useEffect(() => {
    if (!currentUser?.uid) {
      didFetchRef.current = false;
      lastUserIdRef.current = null;

      setUsage(null);
      setEntitlements(null);
      setVideoUsage(null);
      setOptimizerUsage(null);
      setStorageUsage(null);
      setRecentCreatives([]);
      setCustomerIntelligence(null);
      setBrandKitStatus(
        getBrandKitStatus(null)
      );
      setLastUpdated(null);

      return;
    }

    fetchWorkspaceData();
  }, [
    currentUser?.uid,
    fetchWorkspaceData,
  ]);

  useEffect(() => {
    if (!currentUser?.uid) return;

    void fetchWorkspaceData({ force: true });
  }, [
    currentUser?.uid,
    stripe?.tier,
    stripe?.status,
    stripe?.currentPeriodStart,
    stripe?.currentPeriodEnd,
    stripe?.trialPaid,
    stripe?.trialEnd,
    access.trialing,
    fetchWorkspaceData,
  ]);

  const refreshWorkspace = useCallback(
    () =>
      fetchWorkspaceData({
        force: true,
      }),
    [fetchWorkspaceData]
  );

  useEffect(() => {
    if (!currentUser?.uid || typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const sessionId = params.get("credit_session_id");
    if (!sessionId || params.get("credit_success") !== "1") return;
    let cancelled = false;
    (async () => {
      try {
        const token = await currentUser.getIdToken(true);
        const data = await claimCreditPurchase({ sessionId, token });
        if (!cancelled && data?.track && typeof window.gtag === "function") {
          window.gtag("event", "purchase", {
            transaction_id: data.transactionId, value: Number(data.value || 0),
            currency: data.currency || "USD",
            items: [{ item_id: data.packId, item_name: data.packName, price: Number(data.value || 0), quantity: 1 }],
          });
        }
        if (!cancelled) await fetchWorkspaceData({ force: true });
      } catch (error) {
        console.warn("[ADGen] Credit purchase sync failed:", error);
      } finally {
        if (!cancelled) {
          const url = new URL(window.location.href);
          url.searchParams.delete("credit_success");
          url.searchParams.delete("credit_session_id");
          window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
        }
      }
    })();
    return () => { cancelled = true; };
  }, [currentUser, fetchWorkspaceData]);

  // Server-confirmed milestones; never infer a purchase from the trial checkout.
  useEffect(() => {
    if (!currentUser?.uid || !apiBase || typeof window === "undefined") return undefined;
    let stopped = false;
    let running = false;
    const flushMilestones = async () => {
      if (stopped || running || typeof window.gtag !== "function") return;
      running = true;
      try {
        const token = await currentUser.getIdToken();
        const response = await fetch(`${apiBase}/analytics/claim-trial-milestones`, {
          method: "POST", headers: { Authorization: `Bearer ${token}` },
        });
        if (!response.ok) return;
        const result = await response.json();
        for (const event of result.events || []) {
          // purchase is the existing GA4 ecommerce event. Do not emit a second
          // revenue-bearing custom event for the same paid invoice.
          window.gtag("event", event.name === "purchase_completed" ? "purchase" : event.name, event.params || {});
        }
      } catch (error) {
        console.warn("[ADGen] Acquisition analytics unavailable:", error);
      } finally {
        running = false;
      }
    };
    void flushMilestones();
    const timer = window.setInterval(flushMilestones, 300000);
    window.addEventListener("focus", flushMilestones);
    return () => { stopped = true; window.clearInterval(timer); window.removeEventListener("focus", flushMilestones); };
  }, [currentUser, apiBase, stripe?.trialPaid, stripe?.status]);

  const contextValue = useMemo(
    () => ({
      currentUser,
      stripe,
      userDoc,
      isAdmin,
      planLabel,
      entitlements,
      usage,
      videoUsage,
      optimizerUsage,
      storageUsage,
      recentCreatives,
      customerIntelligence,
      brandKitStatus,
      loading,
      lastUpdated,
      refreshWorkspace,
    }),
    [
      currentUser,
      stripe,
      userDoc,
      isAdmin,
      planLabel,
      entitlements,
      usage,
      videoUsage,
      optimizerUsage,
      storageUsage,
      recentCreatives,
      customerIntelligence,
      brandKitStatus,
      loading,
      lastUpdated,
      refreshWorkspace,
    ]
  );

  return (
    <WorkspaceContext.Provider value={contextValue}>
      {children}
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace() {
  return useContext(WorkspaceContext);
}