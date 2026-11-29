import { billingPlanLabel, billingRate, scheduledChange, trialBillingCopy } from "../utils/billingSchedule";
import useTrialClock from "../hooks/useTrialClock";
import { planAccess, trialEndLabel, trialRemainingLabel } from "../utils/planAccess";
import React, { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  BadgeCheck,
  CreditCard,
  HardDrive,
  Image,
  LogIn,
  Mail,
  RefreshCw,
  Settings,
  ShieldCheck,
  Sparkles,
  Video,
} from "lucide-react";
import { useAuth } from "../AuthProvider";
import { createPortalSession, syncSubscription } from "../api/payments";
import { auth } from "../firebaseConfig";
import "./MyAccount.css";
import CreditPackModal from "../components/billing/CreditPackModal";

const SECTION_IDS = {
  account: "account",
  subscription: "subscription",
  usage: "usage",
};

function formatStorageValue(bytes = 0) {
  const safeBytes = Math.max(0, Number(bytes) || 0);
  const KB = 1024;
  const MB = 1024 ** 2;
  const GB = 1024 ** 3;

  if (safeBytes >= GB) return `${(safeBytes / GB).toFixed(2)} GB`;
  if (safeBytes >= MB) return `${(safeBytes / MB).toFixed(2)} MB`;
  if (safeBytes >= KB) return `${(safeBytes / KB).toFixed(1)} KB`;
  return `${Math.round(safeBytes)} B`;
}

function UsageRow({
  icon: Icon,
  label,
  value,
  used = 0,
  cap = 0,
  helper,
  warning = false,
}) {
  const safeCap = Math.max(0, Number(cap) || 0);
  const safeUsed = Math.max(0, Number(used) || 0);
  const percent = safeCap > 0 ? Math.min(100, Math.round((safeUsed / safeCap) * 100)) : 0;

  return (
    <div className={`acct-v2-usage-row ${warning ? "is-warning" : ""}`}>
      <div className="acct-v2-usage-icon">
        <Icon size={18} />
      </div>

      <div className="acct-v2-usage-main">
        <div className="acct-v2-usage-top">
          <span>{label}</span>
          <strong>{value}</strong>
        </div>

        <div className="acct-v2-progress" aria-hidden="true">
          <span style={{ width: `${percent}%` }} />
        </div>

        {helper && <p>{helper}</p>}
      </div>
    </div>
  );
}

export default function MyAccount() {
  const navigate = useNavigate();
  const location = useLocation();
  const { currentUser, stripe, userDoc } = useAuth();
  const trialClock = useTrialClock(stripe);
  const trialLive = planAccess({ ...userDoc, stripe }, trialClock).trialing;

  const [activeSection, setActiveSection] = useState(SECTION_IDS.account);
  const [loadingPortal, setLoadingPortal] = useState(false);
  const [error, setError] = useState("");
  const [usage, setUsage] = useState(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState("");
  const [videoUsage, setVideoUsage] = useState(null);
  const [videoUsageLoading, setVideoUsageLoading] = useState(false);
  const [videoUsageError, setVideoUsageError] = useState("");
  const [optimizerUsage, setOptimizerUsage] = useState(null);
  const [optimizerUsageLoading, setOptimizerUsageLoading] = useState(false);
  const [optimizerUsageError, setOptimizerUsageError] = useState("");
  const [storageUsage, setStorageUsage] = useState(null);
  const [storageLoading, setStorageLoading] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [billingSyncing, setBillingSyncing] = useState(false);
  const [billingRefreshFailed, setBillingRefreshFailed] = useState(false);
  const [accountAccess, setAccountAccess] = useState(null);
  const [entitlements, setEntitlements] = useState(null);
  const [creditPacksOpen, setCreditPacksOpen] = useState(false);

  const apiBase = (process.env.REACT_APP_API_BASE_URL || "").trim();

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

  const statusLabels = useMemo(
    () => ({
      active: "Active",
      trialing: "Trialing",
      past_due: "Past due",
      pending: "Pending",
      inactive: "Inactive",
      canceled: "Canceled",
    }),
    []
  );

  const formatUnixDate = (seconds) => {
    if (!seconds) return "—";

    return new Date(seconds * 1000).toLocaleDateString(undefined, {
      year: "numeric",
      month: "long",
      day: "numeric",
    });
  };

  const formatBillingPeriod = (data) => {
    if (!data) return "—";

    if (data.periodSource === "pro_trial") {
      const start = data.periodStart || stripe?.trialStart;
      const end = data.periodEnd || stripe?.trialEnd;
      return start && end
        ? `${formatUnixDate(start)} – ${formatUnixDate(end)}`
        : end ? `Trial ends ${formatUnixDate(end)}` : "—";
    }

    if (data.periodSource === "stripe" && data.periodStart && data.periodEnd) {
      return `${formatUnixDate(data.periodStart)} – ${formatUnixDate(data.periodEnd)}`;
    }

    if (String(data.month || "").startsWith("pro_trial:")) return "—";
    return data.month || "—";
  };

  const formatResetText = (data) => {
    if (!data) return "Usage reset date unavailable";

    if (data.periodSource === "pro_trial") {
      const end = data.periodEnd || stripe?.trialEnd;
      return end ? `Trial ends ${formatUnixDate(end)}` : "Trial allowance";
    }

    if (data.periodSource === "stripe" && data.periodEnd) {
      return `Resets ${formatUnixDate(data.periodEnd)}`;
    }

    return "Resets monthly";
  };

  const getToken = async () => {
    const user = auth.currentUser;
    if (!user) throw new Error("Not logged in.");
    return user.getIdToken();
  };

  async function fetchAccountAccess() {
    try {
      if (!apiBase) return;

      const token = await getToken();
      const response = await fetch(`${apiBase}/me`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      const data = await response.json().catch(() => null);
      if (response.ok && data) {
        setAccountAccess({
          tier: data.tier ?? null,
          status: data.status ?? null,
        });
      }
    } catch {
      // Non-fatal: fall back to the existing Firestore/Stripe display data.
      setAccountAccess(null);
    }
  }

  async function fetchUsage() {
    setUsageError("");
    setUsageLoading(true);

    try {
      if (!apiBase) {
        throw new Error(
          "Missing REACT_APP_API_BASE_URL at build time. Rebuild frontend."
        );
      }

      const token = await getToken();
      const response = await fetch(`${apiBase}/usage`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      const data = await response.json().catch(() => null);

      if (!response.ok) {
        const detail =
          data?.detail ||
          data?.message ||
          `Failed to load usage (${response.status})`;

        throw new Error(
          typeof detail === "string" ? detail : JSON.stringify(detail)
        );
      }

      setUsage(data);
    } catch (requestError) {
      setUsage(null);
      setUsageError(requestError?.message || "Failed to load usage.");
    } finally {
      setUsageLoading(false);
    }
  }

  async function fetchVideoUsage() {
    setVideoUsageError("");
    setVideoUsageLoading(true);

    try {
      if (!apiBase) {
        throw new Error(
          "Missing REACT_APP_API_BASE_URL at build time. Rebuild frontend."
        );
      }

      const token = await getToken();
      const response = await fetch(`${apiBase}/video/usage`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      const data = await response.json().catch(() => null);

      if (!response.ok) {
        const detail =
          data?.detail ||
          data?.message ||
          `Failed to load video usage (${response.status})`;

        throw new Error(
          typeof detail === "string" ? detail : JSON.stringify(detail)
        );
      }

      setVideoUsage(data);
    } catch (requestError) {
      setVideoUsage(null);
      setVideoUsageError(
        requestError?.message || "Failed to load video usage."
      );
    } finally {
      setVideoUsageLoading(false);
    }
  }

  async function fetchOptimizerUsage() {
    setOptimizerUsageError("");
    setOptimizerUsageLoading(true);

    try {
      if (!apiBase) {
        throw new Error(
          "Missing REACT_APP_API_BASE_URL at build time. Rebuild frontend."
        );
      }

      const token = await getToken();
      const response = await fetch(`${apiBase}/me/entitlements`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      const data = await response.json().catch(() => null);

      if (!response.ok) {
        const detail =
          data?.detail ||
          data?.message ||
          `Failed to load optimizer usage (${response.status})`;

        throw new Error(
          typeof detail === "string" ? detail : JSON.stringify(detail)
        );
      }

      setEntitlements(data);
      setOptimizerUsage(data?.usage?.optimizerRuns || null);

      if (data?.usage?.storage) {
        setStorageUsage(data.usage.storage);
      }
    } catch (requestError) {
      setOptimizerUsage(null);
      setOptimizerUsageError(
        requestError?.message || "Failed to load optimizer usage."
      );
    } finally {
      setOptimizerUsageLoading(false);
    }
  }

  async function fetchStorageUsage() {
    setStorageLoading(true);

    try {
      if (!apiBase) return;

      const token = await getToken();
      const response = await fetch(`${apiBase}/storage/usage`, {
        headers: { Authorization: `Bearer ${token}` },
      });

      if (response.ok) {
        setStorageUsage(await response.json());
      }
    } catch {
      setStorageUsage(null);
    } finally {
      setStorageLoading(false);
    }
  }

  const refreshUsage = async () => {
    await Promise.all([
      fetchAccountAccess(),
      fetchUsage(),
      fetchVideoUsage(),
      fetchOptimizerUsage(),
      fetchStorageUsage(),
    ]);
  };

  useEffect(() => {
    if (!currentUser?.uid) return;

    refreshUsage();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentUser?.uid, stripe?.status, stripe?.tier, stripe?.trialPaid, stripe?.trialEnd, trialLive]);

  useEffect(() => {
    if (!currentUser?.uid) return;

    const params = new URLSearchParams(location.search);
    const returnedFromBilling =
      params.get("billing_return") === "1" ||
      localStorage.getItem("adgen_billing_portal_return") === "1";

    // Also refresh an existing subscription when My Account is opened. This
    // handles a schedule created before the schedule webhooks were enabled.
    if (!returnedFromBilling && !stripe?.subscriptionId) return;

    let cancelled = false;

    const synchronizeBillingReturn = async () => {
      try {
        setBillingSyncing(true);
        setBillingRefreshFailed(false);
        setError("");

        const token = await currentUser.getIdToken(true);
        await syncSubscription({ token });

        if (!cancelled) {
          await refreshUsage();
          if (returnedFromBilling) {
            localStorage.removeItem("adgen_billing_portal_return");
            if (params.get("billing_return") === "1") navigate("/account", { replace: true });
          }
        }
      } catch (syncError) {
        if (!cancelled) {
          setBillingRefreshFailed(true);
          setError(
            syncError?.message ||
              "ADGen could not refresh billing details. Check your upcoming plan in the secure billing portal."
          );
        }
      } finally {
        if (!cancelled) {
          setBillingSyncing(false);
        }
      }
    };

    void synchronizeBillingReturn();

    return () => {
      cancelled = true;
    };
    // refreshUsage intentionally uses the current authenticated account.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentUser?.uid, stripe?.subscriptionId, location.search, navigate]);

  if (!currentUser) {
    return (
      <main className="acct-v2-page">
        <section className="acct-v2-login-state">
          <div className="acct-v2-login-card">
            <span className="acct-v2-login-icon">
              <LogIn size={22} />
            </span>
            <h1>Sign in to view your account.</h1>
            <p>
              Access your subscription, billing details, and usage limits.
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

  // Use the backend's canonical workspace tier/status for display. This keeps
  // Free users correctly shown as Free + Active instead of treating the
  // absence of a Stripe subscription as an inactive ADGen account.
  const access = planAccess({ ...userDoc, stripe }, trialClock);
  const tier = stripe?.isProTrial || access.trialing ? access.tier : accountAccess?.tier ?? access.tier;
  const status = String(
    stripe?.isProTrial || access.trialing ? access.status : accountAccess?.status ?? access.status
  ).toLowerCase();
  const requestedTier = (stripe?.requestedTier || "").trim();
  const hasRequestedTier = Boolean(requestedTier);
  const requestedLabel = tierLabels[requestedTier] || requestedTier;
  const currentLabel = access.trialing ? "Pro Trial" : tierLabels[tier] || tier;
  const upcomingChange = billingRefreshFailed ? null : scheduledChange(stripe, trialClock);
  const cancellationDate = Number(stripe?.accessEndsAt || (stripe?.cancelAtPeriodEnd ? (access.trialing ? stripe?.trialEnd : stripe?.currentPeriodEnd) : 0)) || null;
  const nextRate = billingRate(upcomingChange);
  const statusLabel = statusLabels[status] || status;
  const hasWorkspaceAccess =
    status === "active" ||
    status === "trialing" ||
    status === "past_due";

  // Billing actions must remain based on Stripe itself. A Free workspace can be
  // active without having a Stripe subscription.
  const hasActiveStripeSubscription =
    Boolean(stripe?.subscriptionId) &&
    ["active", "trialing", "past_due"].includes(
      String(stripe?.status || "").toLowerCase()
    );

  const shouldShowRequestBanner =
    hasRequestedTier && requestedTier !== tier;

  const displayName =
    currentUser.displayName ||
    [userDoc?.firstName, userDoc?.lastName].filter(Boolean).join(" ") ||
    "AdGen user";

  const signInMethod =
    currentUser.providerData?.[0]?.providerId === "google.com"
      ? "Google"
      : "Email and password";

  const imageUsed = Number(usage?.used || 0);
  const imageCap = Number(usage?.cap || 0);
  const videoUsed = Number(videoUsage?.used || 0);
  const videoCap = Number(videoUsage?.cap || 0);
  const purchasedImages = Number(usage?.purchasedRemaining || 0);
  const purchasedVideos = Number(videoUsage?.purchasedRemaining || 0);
  const optimizerUsed = Number(optimizerUsage?.used || 0);
  const optimizerCap = Number(optimizerUsage?.cap || 0);
  const storageUsedBytes = Number(storageUsage?.usedBytes || 0);
  const storageLimitBytes = Number(storageUsage?.limitBytes || 0);

  async function openBillingPortal() {
    setError("");
    setLoadingPortal(true);

    try {
      const user = auth.currentUser;
      if (!user) throw new Error("Not logged in.");

      const token = await user.getIdToken(true);
      localStorage.setItem("adgen_billing_portal_return", "1");

      const response = await createPortalSession(token);
      const url = response?.url || response;

      if (!url) throw new Error("No billing portal URL returned.");

      window.location.href = url;
    } catch (portalError) {
      localStorage.removeItem("adgen_billing_portal_return");
      setError(portalError?.message || "Could not open billing portal.");
    } finally {
      setLoadingPortal(false);
    }
  }

  const confirmRequestedTier = async () => {
    if (hasActiveStripeSubscription) {
      await openBillingPortal();
    } else {
      navigate(`/subscribe?tier=${encodeURIComponent(requestedTier)}`);
    }
  };

  const dismissRequestedTier = async () => {
    setError("");

    try {
      if (!apiBase) {
        throw new Error(
          "Missing REACT_APP_API_BASE_URL at build time. Rebuild frontend."
        );
      }

      if (!window.confirm("Dismiss this plan change request?")) return;

      setDismissing(true);

      const token = await auth.currentUser.getIdToken(true);
      const response = await fetch(
        `${apiBase}/users/me/tier/clear-request`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
        }
      );

      const data = await response.json().catch(() => null);

      if (!response.ok) {
        const detail =
          data?.detail ||
          data?.message ||
          `Failed to dismiss request (${response.status})`;

        throw new Error(
          typeof detail === "string" ? detail : JSON.stringify(detail)
        );
      }
    } catch (dismissError) {
      setError(
        dismissError?.message || "Failed to dismiss the plan request."
      );
    } finally {
      setDismissing(false);
    }
  };

  const scrollToSection = (sectionId) => {
    setActiveSection(sectionId);

    document
      .getElementById(`acct-v2-${sectionId}`)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <main className="acct-v2-page">
      <div className="acct-v2-background" aria-hidden="true" />

      <div className="acct-v2-shell">
        <header className="acct-v2-header">
          <div>
            <span className="acct-v2-eyebrow">Account settings</span>
            <h1>My Account</h1>
            <p>
              Manage your profile, subscription, billing, and usage limits.
            </p>
          </div>

          <div className="acct-v2-plan-badge">
            <span>{currentLabel}</span>
            <strong className={`status-${status}`}>{statusLabel}</strong>
          </div>
        </header>

        {billingSyncing && (
          <div className="acct-v2-inline-error" role="status">
            Refreshing your Stripe plan and ADGen access…
          </div>
        )}

        {error && (
          <div className="acct-v2-error" role="alert">
            <span>!</span>
            <p>{error}</p>
          </div>
        )}

        <div className="acct-v2-layout">
          <aside className="acct-v2-sidebar">
            <div className="acct-v2-sidebar-card">
              <span className="acct-v2-sidebar-label">Settings</span>

              {[
                {
                  id: SECTION_IDS.account,
                  label: "Account",
                  icon: Settings,
                },
                {
                  id: SECTION_IDS.subscription,
                  label: "Subscription & billing",
                  icon: CreditCard,
                },
                {
                  id: SECTION_IDS.usage,
                  label: "Usage & limits",
                  icon: HardDrive,
                },
              ].map(({ id, label, icon: Icon }) => (
                <button
                  key={id}
                  type="button"
                  className={activeSection === id ? "is-active" : ""}
                  onClick={() => scrollToSection(id)}
                >
                  <Icon size={17} />
                  <span>{label}</span>
                </button>
              ))}
            </div>

            <div className="acct-v2-help-card">
              <ShieldCheck size={20} />
              <h2>Need account help?</h2>
              <p>
                Contact billing@adgenmcm.com for subscription or payment support.
              </p>
              <a href="mailto:billing@adgenmcm.com">Contact billing</a>
               <p>
                Contact support@adgenmcm.com for account support.
              </p>
              <a href="mailto:support@adgenmcm.com">Contact support</a>
            </div>
          </aside>

          <div className="acct-v2-content">
            <section
              id="acct-v2-account"
              className="acct-v2-panel"
            >
              <div className="acct-v2-panel-head">
                <div>
                  <span className="acct-v2-panel-kicker">Profile</span>
                  <h2>Account information</h2>
                  <p>
                    The identity and sign-in details associated with your AdGen account.
                  </p>
                </div>

                <span className="acct-v2-panel-icon">
                  <Settings size={20} />
                </span>
              </div>

              <div className="acct-v2-profile">
                <div className="acct-v2-avatar">
                  {displayName.charAt(0).toUpperCase()}
                </div>

                <div>
                  <h3>{displayName}</h3>
                  <p>{currentUser.email || "—"}</p>
                </div>

                <span className="acct-v2-verified">
                  <BadgeCheck size={15} />
                  {currentUser.emailVerified ? "Verified" : "Not verified"}
                </span>
              </div>

              <div className="acct-v2-detail-list">
                <div>
                  <span>Email address</span>
                  <strong>{currentUser.email || "—"}</strong>
                </div>

                <div>
                  <span>Sign-in method</span>
                  <strong>{signInMethod}</strong>
                </div>

                <div>
                  <span>Email verification</span>
                  <strong>
                    {currentUser.emailVerified ? "Verified" : "Pending"}
                  </strong>
                </div>
              </div>
            </section>

            <section
              id="acct-v2-subscription"
              className="acct-v2-panel"
            >
              <div className="acct-v2-panel-head">
                <div>
                  <span className="acct-v2-panel-kicker">Plan & payments</span>
                  <h2>Subscription & billing</h2>
                  <p>
                    Review your plan, renewal details, invoices, and payment settings.
                  </p>
                </div>

                <span className="acct-v2-panel-icon">
                  <CreditCard size={20} />
                </span>
              </div>

              {shouldShowRequestBanner && (
                <div className="acct-v2-request">
                  <div>
                    <span>Plan change requested</span>
                    <h3>{requestedLabel}</h3>
                    <p>
                      Your current plan is {currentLabel}. Confirm the requested
                      change or dismiss it.
                    </p>
                  </div>

                  <div className="acct-v2-request-actions">
                    <button
                      type="button"
                      className="acct-v2-primary"
                      onClick={confirmRequestedTier}
                      disabled={
                        !requestedTier ||
                        loadingPortal ||
                        dismissing
                      }
                    >
                      {hasActiveStripeSubscription
                        ? "Confirm in billing"
                        : "Confirm and subscribe"}
                    </button>

                    <button
                      type="button"
                      className="acct-v2-secondary"
                      onClick={dismissRequestedTier}
                      disabled={dismissing || loadingPortal}
                    >
                      {dismissing ? "Dismissing…" : "Dismiss"}
                    </button>
                  </div>
                </div>
              )}

              <div className="acct-v2-subscription-summary">
                <div className="acct-v2-subscription-main">
                  <span>Current plan</span>
                  <h3>{currentLabel}</h3>
                  <p>
                    {hasWorkspaceAccess
                      ? tier === "free"
                        ? "Your Free workspace is active."
                        : "Your workspace has active access."
                      : "Choose a plan to activate your workspace."}
                  </p>
                </div>

                <div className="acct-v2-subscription-status">
                  <span>Status</span>
                  <strong className={`status-${status}`}>
                    {statusLabel}
                  </strong>
                </div>
              </div>

              {access.trialing && (
                <div className="acct-v2-trial-note acct-v2-trial-active">
                  <div className="acct-v2-trial-heading">
                    <span className="acct-v2-trial-icon" aria-hidden="true"><Sparkles size={19} /></span>
                    <div>
                      <h3>10-day Pro free trial</h3>
                      <p className="acct-v2-trial-countdown">{trialRemainingLabel(stripe?.trialEnd, trialClock)} · Ends {trialEndLabel(stripe?.trialEnd)}</p>
                    </div>
                  </div>
                  <p>{billingSyncing ? "Refreshing your Stripe renewal details…" : billingRefreshFailed ? "Open the secure billing portal to confirm your upcoming plan and payment." : trialBillingCopy(stripe, trialClock)}</p>
                  <p><strong>Trial allowances:</strong> 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage.</p>
                  <button type="button" className="acct-v2-secondary" onClick={openBillingPortal} disabled={loadingPortal}>Manage or cancel trial <ArrowRight size={15} /></button>
                </div>
              )}
              {stripe?.isProTrial && !stripe?.trialPaid && !access.trialing && ["active", "past_due", "incomplete", "unpaid"].includes(stripe?.rawStatus) && (
                <div className="acct-v2-trial-note">
                  <h3>Trial ended</h3>
                  <p>Your trial has ended. Paid access requires successful payment.</p>
                  <button type="button" className="acct-v2-secondary" onClick={openBillingPortal} disabled={loadingPortal}>Manage payment</button>
                </div>
              )}
              {upcomingChange && !billingSyncing && (
                <div className="acct-v2-trial-note acct-v2-scheduled-note">
                  <span className="acct-v2-scheduled-eyebrow">Scheduled plan change</span>
                  <h3>{currentLabel} <ArrowRight size={15} /> {billingPlanLabel(upcomingChange.tier)}</h3>
                  {nextRate && <strong className="acct-v2-scheduled-rate">{nextRate} <small>+ applicable tax</small></strong>}
                  <p>Scheduled for {formatUnixDate(upcomingChange.effectiveAt)}. Your current plan and allowances remain in place until the change takes effect.</p>
                  <p>Review the final payment and manage your scheduled change in the secure billing portal.</p>
                </div>
              )}
              {cancellationDate && !billingSyncing && !billingRefreshFailed && ["active", "trialing", "past_due"].includes(stripe?.rawStatus || stripe?.status) && (
                <div className="acct-v2-trial-note acct-v2-scheduled-note">
                  <span className="acct-v2-scheduled-eyebrow">Scheduled cancellation</span>
                  <h3>Subscription ends {formatUnixDate(cancellationDate)}</h3>
                  <p>Your subscription is scheduled to end on this date. After it ends, your workspace returns to Free and unused purchased credits remain on your account.</p>
                </div>
              )}
              {entitlements?.usage?.campaignAnalyses?.cap != null && (
                <div className="acct-v2-trial-note acct-v2-analysis-note">
                  <span>Campaign analyses remaining</span>
                  <strong>{entitlements.usage.campaignAnalyses.remaining} / {entitlements.usage.campaignAnalyses.cap}</strong>
                  <p>{access.trialing ? "For this trial" : "This billing cycle"}</p>
                </div>
              )}
              <div className="acct-v2-detail-list">
                <div>
                  <span>Billing period</span>
                  <strong>{formatBillingPeriod(access.trialing ? {
                    periodSource: "pro_trial",
                    periodStart: stripe?.trialStart,
                    periodEnd: stripe?.trialEnd,
                  } : usage)}</strong>
                </div>

                <div>
                  <span>{access.trialing ? "Trial ends" : "Renewal or reset date"}</span>
                  <strong>
                    {formatUnixDate(access.trialing ? stripe?.trialEnd : usage?.periodEnd)}
                  </strong>
                </div>
              </div>

              <div className="acct-v2-actions">
                {stripe?.subscriptionId &&
                  ["active", "trialing", "past_due"].includes(
                    String(stripe?.status || "").toLowerCase()
                  ) ? (
                    <button
                      type="button"
                      className="acct-v2-primary"
                      onClick={openBillingPortal}
                      disabled={loadingPortal}
                    >
                      {loadingPortal
                        ? "Opening billing…"
                        : "Open secure billing portal"}
                      {!loadingPortal && <ArrowRight size={17} />}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="acct-v2-primary"
                      onClick={() => navigate("/subscribe?upgrade=1")}
                    >
                      Upgrade Plan
                      <ArrowRight size={17} />
                    </button>
                  )}

                <button
                  type="button"
                  className="acct-v2-secondary"
                  onClick={() => navigate("/pricing")}
                >
                  Compare plans
                </button>
              </div>

              <div className="acct-v2-secure-billing">
                <div className="acct-v2-billing-icon">
                  <ShieldCheck size={21} />
                </div>

                <div>
                  <h3>Secure billing portal</h3>
                  <p>
                    {access.trialing
                      ? "Update your payment method, view invoices, or cancel your trial securely."
                      : "Update your payment method, view invoices, or change your subscription securely."}
                  </p>
                </div>
              </div>

              <div className="acct-v2-billing-note">
                <Mail size={16} />
                <span>
                  Billing questions? Contact{" "}
                  <a href="mailto:billing@adgenmcm.com">
                    billing@adgenmcm.com
                  </a>
                  .
                </span>
              </div>
            </section>

            <section
              id="acct-v2-usage"
              className="acct-v2-panel"
            >
              <div className="acct-v2-panel-head">
                <div>
                  <span className="acct-v2-panel-kicker">Capacity</span>
                  <h2>Usage & limits</h2>
                  <p>
                    Monitor the monthly limits included with your plan.
                  </p>
                </div>

                <button
                  type="button"
                  className="acct-v2-refresh"
                  onClick={refreshUsage}
                  disabled={
                    usageLoading ||
                    videoUsageLoading ||
                    optimizerUsageLoading ||
                    storageLoading
                  }
                >
                  <RefreshCw
                    size={16}
                    className={
                      usageLoading ||
                      videoUsageLoading ||
                      optimizerUsageLoading ||
                      storageLoading
                        ? "is-spinning"
                        : ""
                    }
                  />
                  Refresh
                </button>
              </div>

              {(usageError ||
                videoUsageError ||
                optimizerUsageError) && (
                <div className="acct-v2-inline-error">
                  {usageError ||
                    videoUsageError ||
                    optimizerUsageError}
                </div>
              )}

              <div className="acct-v2-credit-wallet">
                <div className="acct-v2-credit-wallet-head">
                  <div>
                    <span className="acct-v2-credit-wallet-kicker">Purchased credits</span>
                    <h3>Your non-expiring credit balance</h3>
                    <p>
                      Purchased credits stay separate from your plan allowance and remain available until you use them.
                    </p>
                  </div>

                  <button
                    type="button"
                    className="acct-v2-primary acct-v2-credit-wallet-buy"
                    onClick={() => setCreditPacksOpen(true)}
                  >
                    Buy more credits
                  </button>
                </div>

                <div className="acct-v2-credit-wallet-grid">
                  <article className="acct-v2-credit-wallet-card">
                    <div className="acct-v2-credit-wallet-card-icon">
                      <Image size={19} />
                    </div>
                    <div>
                      <span>Image credits</span>
                      <strong>{purchasedImages}</strong>
                      <small>available · never expire</small>
                    </div>
                  </article>

                  <article className="acct-v2-credit-wallet-card">
                    <div className="acct-v2-credit-wallet-card-icon">
                      <Video size={19} />
                    </div>
                    <div>
                      <span>Video credits</span>
                      <strong>{purchasedVideos}</strong>
                      <small>available · never expire</small>
                    </div>
                  </article>
                </div>
              </div>

              <div className="acct-v2-usage-list">
                <UsageRow
                  icon={Image}
                  label="Image generations"
                  value={
                    usage
                      ? `${imageUsed} / ${imageCap}`
                      : "Unavailable"
                  }
                  used={imageUsed}
                  cap={imageCap}
                  helper={formatResetText(usage)}
                  warning={imageCap > 0 && imageUsed / imageCap >= 0.8}
                />

                <UsageRow
                  icon={Video}
                  label="Video credits"
                  value={
                    videoUsage
                      ? `${videoUsed} / ${videoCap}`
                      : "Unavailable"
                  }
                  used={videoUsed}
                  cap={videoCap}
                  helper={
                    videoUsage?.enabled === false
                      ? "Not included with this plan"
                      : formatResetText(videoUsage)
                  }
                  warning={
                    videoCap > 0 && videoUsed / videoCap >= 0.8
                  }
                />

                <UsageRow
                  icon={Sparkles}
                  label="Optimizer runs"
                  value={
                    optimizerCap > 0
                      ? `${optimizerUsed} / ${optimizerCap}`
                      : "Not included"
                  }
                  used={optimizerUsed}
                  cap={optimizerCap}
                  helper={
                    optimizerCap > 0
                      ? formatResetText(optimizerUsage)
                      : "Not included with this plan"
                  }
                  warning={
                    optimizerCap > 0 &&
                    optimizerUsed / optimizerCap >= 0.8
                  }
                />

                <UsageRow
                  icon={HardDrive}
                  label="Creative storage"
                  value={
                    storageUsage
                      ? `${formatStorageValue(
                          storageUsedBytes
                        )} / ${formatStorageValue(
                          storageLimitBytes
                        )}`
                      : "Unavailable"
                  }
                  used={storageUsedBytes}
                  cap={storageLimitBytes}
                  helper={
                    storageUsage
                      ? `${storageUsage.assetCount || 0} stored assets`
                      : "Storage data is not available yet"
                  }
                  warning={Boolean(storageUsage?.warning)}
                />
              </div>
            </section>

          </div>
        </div>
      </div>
      <CreditPackModal open={creditPacksOpen} onClose={() => setCreditPacksOpen(false)} />
    </main>
  );
}




