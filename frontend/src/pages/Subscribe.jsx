// src/pages/Subscribe.jsx
import React, {
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useAuth } from "../AuthProvider";
import useProTrialEligibility from "../hooks/useProTrialEligibility";
import { planAccess } from "../utils/planAccess";
import {
  doc,
  onSnapshot,
  getFirestore,
  updateDoc
} from "firebase/firestore";
import {
  createCheckoutSession,
  createPortalSession,
  syncSubscription,
} from "../api/payments";
import { Link, useNavigate, useLocation } from "react-router-dom";
import {
  ArrowRight,
  Check,
  CreditCard,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import "./Subscribe.css";

import { trackEvent } from "../analytics/tracking";
import CreditPackModal from "../components/billing/CreditPackModal";

const db = getFirestore();

const API_BASE = (
  process.env.REACT_APP_API_BASE_URL || "http://localhost:8000"
).trim();

async function waitForGtag(timeoutMs = 3000) {
  const startedAt = Date.now();

  while (Date.now() - startedAt < timeoutMs) {
    if (
      typeof window !== "undefined" &&
      typeof window.gtag === "function"
    ) {
      return true;
    }

    await new Promise((resolve) => window.setTimeout(resolve, 100));
  }

  return false;
}

async function claimFirstPaidPurchase(currentUser, sessionId) {
  if (!currentUser || !sessionId || !API_BASE) return;

  try {
    // Do not permanently claim the backend event unless GA4 is actually
    // available to receive it in this browser session.
    const hasGtag = await waitForGtag();

    if (!hasGtag) {
      console.warn(
        "[ADGen] Google Analytics is not ready; purchase event was not claimed."
      );
      return;
    }

    const token = await currentUser.getIdToken(true);

    const response = await fetch(
      `${API_BASE}/analytics/claim-first-paid-purchase`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ sessionId }),
      }
    );

    const data = await response.json().catch(() => null);

    if (!response.ok || !data?.track) return;

    window.gtag("event", "purchase", {
      transaction_id: data.transactionId,
      value: Number(data.value || 0),
      currency: data.currency || "USD",
      items: [
        {
          item_id: data.tier || "paid_subscription",
          item_name: data.planName || "ADGen subscription",
          price: Number(data.value || 0),
          quantity: 1,
        },
      ],
    });
  } catch (purchaseError) {
    // Analytics must never interrupt checkout completion or subscription access.
    console.warn(
      "[ADGen] Paid purchase analytics could not be recorded:",
      purchaseError
    );
  }
}


const PLAN_OPTIONS = [
  {
    id: "free",
    label: "Free",
    price: 0,
    eyebrow: "Get started",
    description:
      "Try image generation and create one complimentary short video before upgrading.",
    images: "2 lifetime images",
    videos: "1 bonus video credit",
    optimizer: "No Optimizer",
    brands: "No Brand Kit",
    storage: "250 MB storage",
    features: [
      "Image generation",
      "One 6-second video",
      "Dashboard",
      "My Account",
    ],
  },
  {
    id: "trial_monthly",
    label: "Basic",
    price: 9.99,
    eyebrow: "Explore AdGen",
    description:
      "Experience the connected creative workflow with real image and video generation.",
    images: "10 images",
    videos: "3 video credits",
    optimizer: "No Optimizer",
    brands: "1 Brand Kit",
    storage: "2 GB storage",
    features: [
      "Image generation",
      "Video generation",
      "Ad copy",
      "Creative Studio",
      "Creative Library",
    ],
  },
  {
    id: "starter_monthly",
    label: "Starter",
    price: 34.99,
    eyebrow: "For growing creators",
    description:
      "A dependable monthly creative workflow for freelancers, brands, and small businesses.",
    images: "40 images",
    videos: "6 video credits",
    optimizer: "10 Uses",
    brands: "1 Brand Kit",
    storage: "10 GB storage",
    features: [
      "Everything in Basic",
      "Google Ads & Meta Ads integrations",
      "3 Campaign Intelligence analyses per billing cycle",
      "Creative Optimizer",
      "Higher generation limits",
      "Brand-aware defaults",
      "Creative Studio",
      "Asset storage",
    ],
  },
  {
    id: "pro_monthly",
    label: "Pro",
    price: 79.99,
    eyebrow: "Most popular",
    description:
      "Create, optimize, measure, and improve active campaigns from one connected workspace.",
    images: "100 images",
    videos: "14 video credits",
    optimizer: "20 Optimizer runs",
    brands: "3 Brand Kits",
    storage: "50 GB storage",
    featured: true,
    features: [
      "Everything in Starter",
      "Performance Intelligence",
      "Campaign Intelligence",
      "Winner analysis",
      "Unified Campaign Reporting",
      "Advanced Insights with Google and Meta Ads integration",
    ],
  },
  {
    id: "business_monthly",
    label: "Business",
    price: 199.99,
    eyebrow: "For teams and agencies",
    description:
      "Higher limits and multi-brand capacity for high-volume creative workflows.",
    images: "250 images",
    videos: "32 video credits",
    optimizer: "75 Optimizer runs",
    brands: "10 Brand Kits",
    storage: "200 GB storage",
    features: [
      "Everything in Pro",
      "Priority generation",
      "Expanded storage",
      "Higher optimizer limits",
      "Priority support",
    ],
  },
];

const ALLOWED_TIERS = new Set(PLAN_OPTIONS.map((plan) => plan.id));

export default function Subscribe() {
  const { currentUser, stripe, profileLoading } = useAuth();
  const eligibility = useProTrialEligibility(currentUser, profileLoading, stripe);
  const [freeTrial, setFreeTrial] = useState(() => new URLSearchParams(window.location.search).get("freeTrial") === "1");
  const [status, setStatus] = useState("checking");
  const [stripeInfo, setStripeInfo] = useState(null);
  const [error, setError] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [tier, setTier] = useState(() => { const requested = new URLSearchParams(window.location.search).get("tier"); return ALLOWED_TIERS.has(requested) ? requested : "free"; });
  const [checkoutLoading, setCheckoutLoading] = useState(false);
  const [checkoutAbandoned, setCheckoutAbandoned] = useState(false);
  const [summaryDocked, setSummaryDocked] = useState(false);

  const navigate = useNavigate();
  const location = useLocation();
  const params = useMemo(
    () => new URLSearchParams(location.search),
    [location.search]
  );

  const sessionId = params.get("session_id");
  const success = params.get("success") === "1";
  const upgradeMode = params.get("upgrade") === "1";
  const canceled = params.get("canceled") === "1";
  const addonsMode = params.get("addons") === "1";
  const addonDestination = params.get("destination") || "/dashboard";
  const from = location.state?.from?.pathname || "/dashboard";
  const pollRef = useRef(null);
  const purchaseFiredRef = useRef(false);
  const summaryRef = useRef(null);
  const notice = location.state?.notice || params.get("notice") || "";
  const activationMessage =
    notice === "choose_plan"
      ? "Choose a plan to activate your AdGen workspace."
      : "";

  const selectedPlan =
    PLAN_OPTIONS.find((plan) => plan.id === tier) || PLAN_OPTIONS[1];

  useEffect(() => {
    const requestedTier = (params.get("tier") || "").trim();

    if (requestedTier && ALLOWED_TIERS.has(requestedTier)) {
      setTier(requestedTier);
      setFreeTrial(requestedTier === "pro_monthly" && params.get("freeTrial") === "1");
    }
  }, [params]);

  useEffect(() => {
    const sid = params.get("session_id");

    if (!currentUser && sid) {
      localStorage.setItem("pending_session_id", sid);
    }
  }, [currentUser, params]);

  useEffect(() => {
    if (!currentUser) return;

    const sid = localStorage.getItem("pending_session_id");

    if (!sid) return;

    (async () => {
      try {
        const token = await currentUser.getIdToken(true);
        await syncSubscription({
          sessionId: sid,
          token,
        });

        await claimFirstPaidPurchase(currentUser, sid);
      } finally {
        localStorage.removeItem("pending_session_id");
      }
    })();
  }, [currentUser]);

  useEffect(() => {
    if (!currentUser || !success || !sessionId) return;

    (async () => {
      try {
        setSyncing(true);

        const token = await currentUser.getIdToken(true);
        await syncSubscription({
          sessionId,
          token,
        });

        await claimFirstPaidPurchase(currentUser, sessionId);
      } catch (syncError) {
        console.error("sync-subscription (initial) failed:", syncError);
      } finally {
        setSyncing(false);
      }
    })();
  }, [currentUser, success, sessionId]);

  useEffect(() => {
    if (!currentUser) return undefined;

    const ref = doc(db, "users", currentUser.uid);

    const unsubscribe = onSnapshot(
      ref,
      (snapshot) => {
        const data = snapshot.data();
        const access = planAccess(data);
        const nextStatus = data?.stripe?.status === "pending" ? "pending" : access.status;

        setStatus(nextStatus);
        setStripeInfo(data?.stripe || null);

        const hasWorkspaceAccess =
          nextStatus === "active" ||
          nextStatus === "trialing" ||
          nextStatus === "past_due";

        if (hasWorkspaceAccess) {
          const storedTarget = localStorage.getItem(
            "adgen_post_checkout_redirect"
          );

          const completedCheckout =
            Boolean(success && sessionId) ||
            Boolean(storedTarget);

          const confirmedTier =
            access.tier;

          const confirmedPlan = confirmedTier
            ? PLAN_OPTIONS.find((plan) => plan.id === confirmedTier)
            : null;

          const paidCheckoutConfirmed =
            completedCheckout &&
            nextStatus === "active" &&
            confirmedPlan &&
            confirmedPlan.id !== "free";

          if (completedCheckout && access.trialing) {
            localStorage.removeItem("adgen_post_checkout_redirect");
            navigate("/insights", { replace: true });
            return;
          }
          if (!purchaseFiredRef.current && paidCheckoutConfirmed) {
            purchaseFiredRef.current = true;

            trackEvent("subscription_started", {
              plan: confirmedPlan.id,
              plan_name: confirmedPlan.label,
              value: confirmedPlan.price,
              currency: "USD",
            });
          }

          if (paidCheckoutConfirmed) {
            const destination = storedTarget || "/brand-kit";
            localStorage.removeItem("adgen_post_checkout_redirect");
            navigate(`/subscribe?addons=1&destination=${encodeURIComponent(destination)}`, { replace: true });
            return;
          }

          if (addonsMode) return;

          if (!upgradeMode && !completedCheckout) {
            navigate(from || "/dashboard", { replace: true });
          }
        }
      },
      (snapshotError) => {
        console.error("Firestore onSnapshot error:", snapshotError);
        setError("Unable to read subscription status. Please refresh.");
        setStatus("inactive");
      }
    );

    return () => unsubscribe && unsubscribe();
  }, [
    currentUser,
    navigate,
    from,
    success,
    sessionId,
    upgradeMode,
    addonsMode,
  ]);

  useEffect(() => {
    if (!currentUser || !sessionId || status !== "pending") {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }

      return undefined;
    }

    let attempts = 0;

    pollRef.current = setInterval(async () => {
      attempts += 1;

      try {
        const token = await currentUser.getIdToken(true);
        await syncSubscription({
          sessionId,
          token,
        });
      } catch {
        // Keep polling briefly while Stripe and Firestore finish syncing.
      }

      if (attempts >= 10 && pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    }, 3000);

    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [currentUser, sessionId, status]);




  useEffect(() => {
    let frameId = null;

    const updateDockedState = () => {
      if (frameId) return;

      frameId = window.requestAnimationFrame(() => {
        frameId = null;

        const summary = summaryRef.current;
        if (!summary) return;

        const stickyTop = window.matchMedia("(max-width: 759px)").matches
          ? 88
          : 76;

        setSummaryDocked(
          summary.getBoundingClientRect().top <= stickyTop + 1
        );
      });
    };

    updateDockedState();
    window.addEventListener("scroll", updateDockedState, { passive: true });
    window.addEventListener("resize", updateDockedState);

    return () => {
      if (frameId) {
        window.cancelAnimationFrame(frameId);
      }

      window.removeEventListener("scroll", updateDockedState);
      window.removeEventListener("resize", updateDockedState);
    };
  }, []);

  const openInNewTab = (url) => {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  };

  useEffect(() => {
  const handleWindowFocus = () => {
    if (status !== "pending" || success || sessionId) return;

    window.setTimeout(() => {
      setCheckoutAbandoned(true);
      setSyncing(false);
      localStorage.removeItem("adgen_post_checkout_redirect");

    }, 500);
  };

  window.addEventListener("focus", handleWindowFocus);

  return () => {
    window.removeEventListener("focus", handleWindowFocus);
  };
}, [
  status,
  success,
  sessionId,
]);

  useEffect(() => {
    if (canceled) {
      localStorage.removeItem("adgen_post_checkout_redirect");
      setCheckoutAbandoned(true);
    }
  }, [canceled]);

  const handlePlanSelect = (planId, trialChoice) => {
    setTier(planId);
    // Clicking the already-selected Pro card must not clear the trial choice.
    setFreeTrial((previous) => planId === "pro_monthly" &&
      (typeof trialChoice === "boolean" ? trialChoice : tier === planId && previous));

    if (
      typeof window !== "undefined" &&
      window.matchMedia("(max-width: 759px)").matches
    ) {
      window.requestAnimationFrame(() => {
        summaryRef.current?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        });
      });
    }
  };

  const activateFreePlan = async () => {
    if (!currentUser) return;

    try {
      await updateDoc(
        doc(db, "users", currentUser.uid),
        {
          tier: "free",
          subscriptionStatus: "active",
        }
      );

      trackEvent("free_plan_activated", {
        plan: "free",
      });

      navigate("/subscribe?addons=1&destination=%2Fdashboard", {
        replace: true,
      });
    } catch (err) {
      console.error(err);
      setError("Failed to activate Free plan.");
    }
  };

  const startSubscription = async () => {
    if (!currentUser) {
      navigate("/login", {
        state: {
          from: {
            pathname: "/subscribe",
            search: `?tier=${tier}`,
          },
        },
      });
      return;
    }

    if (freeTrial && (tier !== "pro_monthly" || !eligibility.eligible)) {
      setError("The Pro free trial is not available for this account. Choose a regular paid plan instead.");
      return;
    }
    setError("");
    setCheckoutAbandoned(false);
    setCheckoutLoading(true);

    try {
      if (
        stripe?.subscriptionId &&
        ["active", "trialing", "past_due"].includes(
          String(stripe?.status || "").toLowerCase()
        )
      ) {
        const token = await currentUser.getIdToken(true);
        localStorage.setItem("adgen_billing_portal_return", "1");
        const { url } = await createPortalSession(token);
        window.location.href = url;
        return;
      }

      localStorage.setItem(
        "adgen_post_checkout_redirect",
        "/brand-kit"
      );

      const token = await currentUser.getIdToken(true);
      const { url } = await createCheckoutSession({
        email: currentUser.email,
        tier,
        token,
        freeTrial,
      });

      if (freeTrial) window.location.assign(url);
      else openInNewTab(url);
    } catch (checkoutError) {
      console.error(checkoutError);
      localStorage.removeItem("adgen_post_checkout_redirect");
      setError(checkoutError.message || "Failed to start checkout.");
    } finally {
      setCheckoutLoading(false);
    }
  };

  const openBilling = async () => {
    setError("");

    try {
      if (!stripeInfo?.customerId) {
        setError("No Stripe customer is on file yet. Please subscribe first.");
        return;
      }

      const token = await currentUser.getIdToken(true);
      localStorage.setItem("adgen_billing_portal_return", "1");
      const { url } = await createPortalSession(token);
      window.location.href = url;
    } catch (portalError) {
      console.error(portalError);
      setError(portalError.message || "Failed to open billing portal.");
    }
  };

  const manualRefresh = async () => {
    if (!currentUser || !sessionId) return;

    try {
      setSyncing(true);

      const token = await currentUser.getIdToken(true);
      await syncSubscription({
        sessionId,
        token,
      });
    } catch {
      setError("Refresh failed. Try again in a moment.");
    } finally {
      setSyncing(false);
    }
  };

  const pendingCheckoutIsReturning =
    status === "pending" && Boolean(success && sessionId);

  const showSpinner =
    status === "checking" ||
    syncing ||
    (pendingCheckoutIsReturning && !checkoutAbandoned);

  const isActive =
    status === "active" ||
    status === "trialing" ||
    status === "past_due";

  const planSelectionDisabled = showSpinner || checkoutLoading || (isActive && !upgradeMode);
  const showProTrialOffer = eligibility.eligible && (!isActive || upgradeMode);
  const trialSelected = tier === "pro_monthly" && freeTrial && eligibility.eligible;
  const trialUnavailable = tier === "pro_monthly" && freeTrial && !eligibility.eligible;

  if (!currentUser) {
    return (
      <main className="subscribe-v2-page">
        <section className="subscribe-v2-signin">
          <div className="subscribe-v2-signin-card">
            <span className="subscribe-v2-eyebrow">Account required</span>
            <h1>Sign in to choose your plan.</h1>
            <p>
              Create an account or sign in before continuing to secure Stripe
              checkout.
            </p>
            <button type="button" onClick={() => navigate("/login")}>
              Go to sign in
              <ArrowRight size={18} />
            </button>
          </div>
        </section>
      </main>
    );
  }

  return (
    <main className="subscribe-v2-page">
      <section className="subscribe-v2-hero">
        <div className="subscribe-v2-hero-bg" aria-hidden="true" />

        <div className="subscribe-v2-container subscribe-v2-hero-inner">
          <span className="subscribe-v2-eyebrow">Choose your plan</span>

          <h1>
            <span>Start with the creative workflow</span>
            <span>that fits how you work.</span>
          </h1>

          <p>
              Choose the plan that's right for you. Free users can get started instantly, while paid plans continue through Stripe's secure checkout.
          </p>

          <div className="subscribe-v2-assurances">
            <span>
              <ShieldCheck size={15} />
               No credit card required for Free
            </span>

            <span>
              <CreditCard size={15} />
              Secure Stripe checkout for paid plans
            </span>

            <span>
              <Sparkles size={15} />
              Upgrade anytime
            </span>
          </div>
        </div>
      </section>

      <section className="subscribe-v2-plans">
        <div className="subscribe-v2-container">
          {activationMessage && (
            <div className="subscribe-v2-notice" role="status">
              <span>Activate your workspace</span>
              <p>{activationMessage}</p>
            </div>
          )}

          {checkoutAbandoned && !isActive && (
            <div className="subscribe-v2-checkout-return" role="status">
              <div>
                <span>Checkout not completed</span>
                <p>
                  No payment was made. Resume the same checkout or wait for the previous checkout reservation to expire before choosing a different plan.
                </p>
              </div>

              <button
                type="button"
                onClick={() => setCheckoutAbandoned(false)}
              >
                Dismiss
              </button>
            </div>
          )}

          {showSpinner && (
            <div className="subscribe-v2-processing" role="status">
              <span className="subscribe-v2-spinner" />
              <div>
                <strong>Finalizing your subscription</strong>
                <p>We are syncing your Stripe checkout and AdGen access.</p>
              </div>

              {status === "pending" && !syncing && sessionId && (
                <button type="button" onClick={manualRefresh}>
                  Refresh access
                </button>
              )}
            </div>
          )}

          {error && (
            <div className="subscribe-v2-error" role="alert">
              <span>!</span>
              <p>{error}</p>
            </div>
          )}


          <div
            ref={summaryRef}
            className={`subscribe-v2-summary subscribe-v3-summary ${
              summaryDocked ? "is-docked" : ""
            }`}
          >
            <div key={tier} className="subscribe-v3-summary-copy">
              <span className="subscribe-v2-summary-label">
                <Check size={13} />
                Selected plan
              </span>
              <h2>{selectedPlan.label}</h2>
              <p>
                {trialSelected ? "$0 today · 10-day Pro trial" : selectedPlan.price === 0
                  ? "No credit card required."
                  : `$${selectedPlan.price.toFixed(2)} per month · billed monthly`}
              </p>
            </div>

            <div className="subscribe-v2-summary-actions">
              {tier === "pro_monthly" && showProTrialOffer && (
                <label className="subscribe-v2-trial-choice">
                  <input type="checkbox" checked={freeTrial} onChange={(event) => setFreeTrial(event.target.checked)} disabled={showSpinner || checkoutLoading} />
                  <span>Start with a 10-day free trial instead of paying today.</span>
                </label>
              )}
              {trialSelected && <p className="subscribe-v2-trial-disclosure">Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends. Includes 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage during the trial.</p>}
              {trialUnavailable && <div className="subscribe-v2-trial-disclosure">{eligibility.loading ? "Checking trial eligibility…" : "The free trial is not available for this account."}{!eligibility.loading && <button type="button" className="subscribe-v2-secondary" onClick={() => setFreeTrial(false)}>Choose regular paid Pro instead</button>}</div>}

              {!isActive || upgradeMode ? (
                <button
                  type="button"
                  className="subscribe-v2-primary"
                  onClick={
                    tier === "free"
                      ? activateFreePlan
                      : startSubscription
                  }
                  disabled={showSpinner || checkoutLoading || trialUnavailable}
                >
                  <span>
                    {tier === "free"
                    ? "Start Free"
                    : checkoutLoading
                      ? "Opening checkout…"
                      : trialSelected ? "Start 10-Day Free Trial" : "Continue to Secure Checkout"}
                  </span>

                  {!checkoutLoading && <ArrowRight size={18} />}
                </button>
              ) : (
                <button
                  type="button"
                  className="subscribe-v2-primary"
                  onClick={openBilling}
                >
                  Manage billing
                  <ArrowRight size={18} />
                </button>
              )}

              <Link to="/pricing" className="subscribe-v2-secondary">
                Compare full plan details
              </Link>
            </div>
          </div>

          <div className="subscribe-v3-plan-heading">
            <div>
              <span>Compare plans</span>
              <h2>Choose the workflow that matches your goals.</h2>
              <p>
                Select any plan below. Your action button stays visible while you compare.
              </p>
            </div>
          </div>

          <div className="subscribe-v2-grid" role="group" aria-label="Subscription plans">
            {PLAN_OPTIONS.map((plan, index) => {
              const selected = plan.id === tier;
              const hasTrialOffer = plan.id === "pro_monthly" && showProTrialOffer;

              return (
                <article
                  key={plan.id}
                  className={[
                    "subscribe-v2-card",
                    plan.featured ? "featured" : "",
                    selected ? "selected" : "",
                    planSelectionDisabled ? "is-disabled" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  style={{ "--plan-delay": `${index * 80}ms` }}
                  aria-labelledby={`subscribe-plan-${plan.id}`}
                  onClick={() => {
                    if (!planSelectionDisabled) {
                      handlePlanSelect(plan.id);
                    }
                  }}
                >
                  <div className="subscribe-v2-card-glow" aria-hidden="true" />

                  <button
                    type="button"
                    className="subscribe-v2-card-select"
                    aria-label={`Choose ${plan.label}`}
                    aria-pressed={selected && !(hasTrialOffer && trialSelected)}
                    disabled={planSelectionDisabled}
                    onClick={(event) => {
                      event.stopPropagation();
                      handlePlanSelect(plan.id, hasTrialOffer ? false : undefined);
                    }}
                  >
                    <span className="subscribe-v2-radio" aria-hidden="true">
                      <i />
                    </span>

                    <span>{selected && !(hasTrialOffer && trialSelected) ? (hasTrialOffer ? "Paid Pro selected" : "Selected plan") : `Choose ${plan.label}`}</span>
                  </button>

                  {hasTrialOffer && (
                    <button
                      type="button"
                      className="subscribe-v2-pro-trial-button is-trial subscribe-v2-pro-trial-top"
                      aria-pressed={selected && trialSelected}
                      disabled={planSelectionDisabled}
                      onClick={(event) => {
                        event.stopPropagation();
                        handlePlanSelect(plan.id, true);
                      }}
                    >
                      {selected && trialSelected && <Check size={14} aria-hidden="true" />}
                      {selected && trialSelected ? "Free trial selected" : "Choose 10-day free trial"}
                    </button>
                  )}

                  <span className="subscribe-v2-card-eyebrow">
                    {plan.eyebrow}
                  </span>

                  <div className="subscribe-v2-card-head">
                    <h2 id={`subscribe-plan-${plan.id}`}>{plan.label}</h2>

                    {plan.featured && (
                      <span className="subscribe-v2-popular">Recommended</span>
                    )}
                  </div>

                  {hasTrialOffer && (
                    <span className="subscribe-v2-pro-trial-badge">
                      <Sparkles size={13} aria-hidden="true" />
                      10-day free trial available
                    </span>
                  )}

                  <p className="subscribe-v2-card-description">
                    {plan.description}
                  </p>

                  <div className="subscribe-v2-price">
                    <strong>${plan.price.toFixed(2)}</strong>
                    <span>/ month</span>
                  </div>

                  {hasTrialOffer && (
                    <div className="subscribe-v2-pro-trial-offer" onClick={(event) => event.stopPropagation()}>
                      <strong>Try Pro free for 10 days</strong>
                      <p>$0 subscription charge today. Then $79.99/month plus applicable tax. Card required. Cancel before the trial ends to avoid being charged.</p>
                      <p className="subscribe-v2-pro-trial-allowances">
                        <b>Trial includes:</b> 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage.
                      </p>
                      <p className="subscribe-v2-pro-trial-paid-note">Full paid allowances below unlock after successful payment.</p>
                    </div>
                  )}

                  <div className="subscribe-v2-usage">
                    <span>{plan.images}</span>
                    <span>{plan.videos}</span>
                    <span>{plan.optimizer}</span>
                    <span>{plan.brands}</span>
                    <span>{plan.storage}</span>
                  </div>

                  <div className="subscribe-v2-divider" />

                  <h3>Included</h3>

                  <ul>
                    {plan.features.map((feature) => (
                      <li key={feature}>
                        <span>
                          <Check size={12} />
                        </span>
                        {feature}
                      </li>
                    ))}
                  </ul>
                </article>
              );
            })}
          </div>


          <div className="subscribe-v2-account-note">
            <span>Signed in as</span>
            <strong>{currentUser.email}</strong>
          </div>
        </div>
      </section>
      <CreditPackModal
        open={addonsMode}
        onClose={() => navigate(addonDestination, { replace: true })}
        returnPath={`/subscribe?addons=1&destination=${encodeURIComponent(addonDestination)}`}
        title="Want extra generation credits?"
      />
      </main>
  );
}






