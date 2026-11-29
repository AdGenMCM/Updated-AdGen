import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../AuthProvider";
import "./Pricing.css";

import Reveal from "../components/motion/Reveal";
import MarketingButton from "../components/marketing/actions/MarketingButton";

import { trackEvent } from "../analytics/tracking";
import useProTrialEligibility from "../hooks/useProTrialEligibility";
import CreditPackModal from "../components/billing/CreditPackModal";

const TIERS = [
  {
    id: "free",
    name: "Free",
    price: "$0",
    eyebrow: "Get started",
    description:
      "Explore ADGen and create your first image and video ads with no payment required.",
    images: "2 lifetime",
    videos: "1 lifetime",
    optimizer: "—",
    brands: "—",
    storage: "250 MB",
    cta: "Create Free Account",
    href: "/login",
    includes: [
      "2 lifetime image generations",
      "1 lifetime video credit",
      "Ad copy generation",
      "Dashboard access",
      "Image Generator",
      "My Account",
      "No credit card required",
    ],
  },
  {
    id: "trial_monthly",
    name: "Basic",
    price: "$9.99",
    eyebrow: "Create",
    description:
      "Create professional image and video ads with a consistent brand identity.",
    images: "10",
    videos: "3",
    optimizer: "—",
    brands: "1",
    storage: "2 GB",
    cta: "Choose Basic",
    href: "/subscribe?tier=trial_monthly",
    includes: [
      "Image generation",
      "Ad copy generation",
      "Video generation",
      "Brand Kit",
      "Creative Studio",
      "Creative Library",
    ],
  },
  {
    id: "starter_monthly",
    name: "Starter",
    price: "$34.99",
    eyebrow: "Create & analyze",
    description:
      "Create more ads, connect Google Ads or Meta Ads, and identify campaign improvement opportunities.",
    images: "40",
    videos: "6",
    optimizer: "10",
    brands: "1",
    storage: "10 GB",
    cta: "Choose Starter",
    href: "/subscribe?tier=starter_monthly",
    includes: [
      "Everything in Basic",
      "Google Ads OR Meta Ads (one platform at a time)",
      "3 Campaign Intelligence analyses per billing cycle",
      "Creative Optimizer",
      "Higher image generation limits",
      "More premium video credits",
      "Brand-aware creative defaults",
      "Creative Studio",
      "Library and asset storage",
    ],
  },
  {
    id: "pro_monthly",
    name: "Pro",
    price: "$79.99",
    eyebrow: "Create, analyze & improve",
    description:
      "Connect both ad platforms, uncover campaign insights, and use real performance data to guide creative decisions.",
    images: "100",
    videos: "14",
    optimizer: "20",
    brands: "3",
    storage: "50 GB",
    cta: "Choose Pro",
    href: "/subscribe?tier=pro_monthly",
    highlighted: true,
    includes: [
      "Everything in Starter",
      "Performance Intelligence",
      "Campaign Intelligence",
      "Connect both Google Ads and Meta Ads",
      "Manual performance tracking",
      "Creative DNA",
      "Unified Campaign Reporting",
      "Future generation guidance",
      "Multiple Brand Kits",
    ],
  },
  {
    id: "business_monthly",
    name: "Business",
    price: "$199.99",
    eyebrow: "Scale",
    description:
      "Scale creative production and advertising intelligence across multiple brands with expanded limits and priority support.",
    images: "250",
    videos: "32",
    optimizer: "75",
    brands: "10",
    storage: "200 GB",
    cta: "Choose Business",
    href: "/subscribe?tier=business_monthly",
    includes: [
      "Everything in Pro",
      "10 Brand Kits",
      "Priority generation",
      "Higher optimizer limits",
      "Expanded creative storage",
      "Priority support",
    ],
  },
];

const COMPARISON_ROWS = [
  ["Image generations", "2 lifetime", "10", "40", "100", "250"],
  ["Video credits", "1 lifetime", "3", "6", "14", "32"],
  ["Optimizer runs", "—", "—", "10", "20", "75"],
  ["Brand Kits", "—", "1", "1", "3", "10"],
  ["Creative storage", "250 MB", "2 GB", "10 GB", "50 GB", "200 GB"],
  ["Image generation", true, true, true, true, true],
  ["Ad copy generation", true, true, true, true, true],
  ["Video generation", "One 6-second video", true, true, true, true],
  ["Creative Studio", false, true, true, true, true],
  ["Creative Library", false, true, true, true, true],
  ["Brand Kit", false, true, true, true, true],
  ["Manual performance tracking", false, false, false, true, true],
  ["Google Ads integration", false, false, "Either platform", true, true],
  ["Meta Ads integration", false, false, "Either platform", true, true],
  ["Advertising platforms connected at once", "—", "—", "1", "2", "2"],
  ["Performance Intelligence", false, false, false, true, true],
  ["Campaign Intelligence", false, false, "3 / cycle", true, true],
  ["Unified Campaign Reporting", false, false, false, true, true],
  ["Creative DNA", false, false, false, true, true],
  ["Priority generation", false, false, false, false, true],
];

const FAQS = [
  {
    question: "What is Performance & Campaign Intelligence?",
    answer:
      "Campaign Intelligence helps you understand what is working and identify campaign improvement opportunities. Performance Intelligence uses qualified creative performance patterns to guide future image and video ads. Starter includes 3 campaign analyses per billing cycle; Pro and Business also unlock Performance Intelligence, Creative DNA and Unified Reporting.",
  },
  {
    question: "How does Performance Intelligence work?",
    answer:
      "Performance Intelligence combines data from your Creative Library, manual tracking, Google Ads, and Meta Ads to identify successful creative patterns. Those insights become your Creative DNA, helping guide future image and video generations.",
  },
  {
    question: "How does Campaign Intelligence work?",
    answer:
      "Campaign Intelligence reviews connected advertising campaigns, identifies issues and opportunities, and explains suggested improvements. Starter supports Google Ads or Meta Ads, one platform at a time; Pro and Business support both.",
  },
  {
    question: "What counts as a video credit?",
    answer:
      "A video up to 6 seconds uses 1 credit. A 10-second video uses 2 credits. Credits reset with your billing cycle.",
  },
  {
    question: "Do unused generations roll over?",
    answer:
      "Free includes 2 lifetime image generations that do not reset. Paid image, video, and Optimizer allowances reset at the beginning of each billing cycle.",
  },
  {
    question: "Can I upgrade or downgrade later?",
    answer:
      "Yes. You can manage your plan through My Account and Stripe's secure billing portal.",
  },
  {
    question: "What happens when I reach a limit?",
    answer:
      "Free image generation stops after the 2 lifetime generations are used. Paid-plan generation pauses until the next billing cycle or until you move to a higher plan.",
  },
  {
    question: "What happens if I reach my storage limit?",
    answer:
      "New uploads and generations pause until you free storage or upgrade. Existing assets remain available.",
  },
  {
    question: "How does the Pro free trial work?",
    answer: "Eligible users can choose a 10-day monthly Pro trial with a card on file. No subscription charge is due during the trial. After 10 days, the subscription renews at $79.99/month plus applicable tax unless canceled before expiration in My Account. The trial includes 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage. Full paid allowances begin after successful payment.",
  },
  {
    question: "Can I cancel anytime?",
    answer:
      "Yes. There are no long-term contracts, and subscription management is handled securely through Stripe.",
  },
];

function CheckCell({ value }) {
  if (typeof value !== "boolean") {
    return <span className="pricing-v2-value">{value}</span>;
  }

  return value ? (
    <span className="pricing-v2-check" aria-label="Included">✓</span>
  ) : (
    <span className="pricing-v2-dash" aria-label="Not included">—</span>
  );
}

export default function Pricing() {
  const navigate = useNavigate();
  const { currentUser, stripe, profileLoading } = useAuth();
  const eligibility = useProTrialEligibility(currentUser, profileLoading, stripe);
  const showTrial = !currentUser || eligibility.eligible;
  const [creditPacksOpen, setCreditPacksOpen] = useState(false);

  useEffect(() => {
    trackEvent("view_pricing");
  }, []);

  const getSubscribeDestination = (tier, freeTrial = false) => {
    const search = `?upgrade=1&tier=${encodeURIComponent(tier.id)}${freeTrial ? "&freeTrial=1" : ""}`;

    if (currentUser) {
      return {
        pathname: "/subscribe",
        search,
      };
    }

    return {
      pathname: "/login",
      state: {
        from: {
          pathname: "/subscribe",
          search,
        },
      },
    };
  };

  const openTier = (tier, freeTrial = false) => {
    navigate(getSubscribeDestination(tier, freeTrial));
  };

  return (
    <main className="pricing-page pricing-v2">
      <section className="pricing-v2-hero">
        <div className="pricing-v2-hero-bg" />

        <div className="pricing-v2-container pricing-v2-hero-inner">
          <p className="pricing-v2-eyebrow">Pricing</p>

          <h1>
            <span>Choose the plan that fits</span>
            <span>your creative workflow.</span>
          </h1>

          <p className="pricing-v2-description">
            Start free, scale your production limits, and unlock Performance
            Intelligence when you are ready to learn from campaign results.
          </p>

          <div className="pricing-v2-billing-toggle" aria-label="Billing frequency">
            <button type="button" className="active">Monthly</button>
            <button type="button" disabled>
              Annual
              <span>Coming soon</span>
            </button>
          </div>

          <div className="pricing-v2-proof" aria-label="Pricing assurances">
            <span><i /> No credit card required for Free</span>
            <span><i /> Secure Stripe billing for paid plans</span>
            <span><i /> Performance Intelligence on Pro</span>
          </div>
        </div>
      </section>

      <section className="pricing-v2-plans">
        <div className="pricing-v2-container">
          <div className="pricing-v2-grid">
            {TIERS.map((tier, index) => (
              <Reveal key={tier.id} delay={index * 90}>
                <article
                  className={[
                    "pricing-v2-card",
                    tier.highlighted ? "featured" : "",
                  ].filter(Boolean).join(" ")}
                  role="link"
                  tabIndex={0}
                  aria-label={`${tier.cta}: ${tier.name} plan`}
                  onClick={(event) => {
                    if (event.target.closest("a, button")) return;
                    openTier(tier);
                  }}
                  onKeyDown={(event) => {
                    if (event.target !== event.currentTarget) return;
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      openTier(tier);
                    }
                  }}
                >
                  <div className="pricing-v2-card-glow" aria-hidden="true" />

                  <div className="pricing-v2-card-head">
                    <div>
                      <span className="pricing-v2-card-eyebrow">
                        {tier.eyebrow}
                      </span>
                      <h2>{tier.name}</h2>
                    </div>

                    {tier.highlighted && (
                      <span className="pricing-v2-popular">Recommended</span>
                    )}
                  </div>

                  <p className="pricing-v2-card-description">
                    {tier.description}
                  </p>

                  <div className="pricing-v2-price">
                    <strong>{tier.price}</strong>
                    <span>{tier.id === "free" ? "forever" : "/ month"}</span>
                  </div>

                  {tier.id === "pro_monthly" && showTrial && (
                    <div className="pricing-v2-trial-offer">
                      <MarketingButton size="lg" variant="primary" className="pricing-v2-card-cta" onClick={(event) => { event.stopPropagation(); openTier(tier, true); }}>
                        Start 10-Day Free Trial
                      </MarketingButton>
                      <p>Eligible new subscribers only. Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends.</p>
                      <p>Trial includes 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage. Full paid limits apply after successful payment.</p>
                    </div>
                  )}
                  <MarketingButton
                    onClick={(event) => {
                      event.preventDefault();
                      event.stopPropagation();
                      openTier(tier);
                    }}
                    size="lg"
                    variant={tier.highlighted && !showTrial ? "primary" : "secondary"}
                    className="pricing-v2-card-cta"
                  >
                    {tier.id === "pro_monthly" && showTrial ? "Subscribe Now" : tier.cta}
                  </MarketingButton>

                  <div className="pricing-v2-metrics">
                    <div>
                      <span>Images</span>
                      <strong>{tier.images}</strong>
                    </div>
                    <div>
                      <span>Video credits</span>
                      <strong>{tier.videos}</strong>
                    </div>
                    <div>
                      <span>Optimizer</span>
                      <strong>{tier.optimizer}</strong>
                    </div>
                    <div>
                      <span>Brands</span>
                      <strong>{tier.brands}</strong>
                    </div>
                  </div>

                  <div className="pricing-v2-storage">
                    <span>Creative storage</span>
                    <strong>{tier.storage}</strong>
                  </div>

                  <div className="pricing-v2-divider" />

                  <h3>What is included</h3>

                  <ul>
                    {tier.includes.map((item) => (
                      <li key={item}>
                        <span aria-hidden="true">✓</span>
                        {item}
                      </li>
                    ))}
                  </ul>
                </article>
              </Reveal>
            ))}
          </div>
        </div>
      </section>

      <section className="pricing-credit-packs">
        <div className="pricing-v2-container">
          <Reveal>
            <div className="pricing-v2-section-head">
              <span className="pricing-v2-pill">One-time add-ons</span>
              <h2>Need more generations without changing plans?</h2>
              <p>Purchase extra image or video credits anytime. Purchased credits are separate from plan allowances and never expire.</p>
            </div>
          </Reveal>
          <div className="pricing-credit-grid">
            <article><span>Image Mini</span><strong>10 image credits</strong><b>$4.99</b></article>
            <article><span>Image Plus</span><strong>30 image credits</strong><b>$12.99</b></article>
            <article><span>Video Mini</span><strong>3 video credits</strong><b>$9.99</b></article>
            <article><span>Video Plus</span><strong>8 video credits</strong><b>$22.99</b></article>
          </div>
          <div className="pricing-credit-action"><button type="button" onClick={() => currentUser ? setCreditPacksOpen(true) : navigate("/login", { state: { from: { pathname: "/pricing" } } })}>{currentUser ? "Buy credits" : "Sign in to buy credits"}</button><small>One-time purchase · Credits never expire · Does not change your plan</small></div>
        </div>
      </section>

      <section className="pricing-v2-story">
        <div className="pricing-v2-container">
          <Reveal>
            <div className="pricing-v2-story-head">
              <span className="pricing-v2-pill">One connected platform</span>

              <h2>From campaign insights to better creative.</h2>

              <p>
                Free and Basic support creative production. Starter adds Google Ads OR Meta Ads (one platform at a time) and 3 Campaign Intelligence analyses per billing cycle. Pro and Business connect both platforms and add Performance Intelligence, Unified Reporting and Creative DNA.
              </p>
            </div>
          </Reveal>

          <div className="pricing-v2-story-grid">
            {[
              ["Create", "Generate campaign-ready images, video, copy, hooks, and calls to action."],
              ["Campaign Intelligence", "Understand what is working: identify campaign issues, performance trends and opportunities."],
              ["Refine", "Use your Brand Kit, Creative Studio and Optimizer to prepare consistent creative."],
              ["Performance Intelligence", "Apply what you learn: use qualified results to build Creative DNA and guide future generations."],
            ].map(([title, text], index) => (
              <Reveal key={title} delay={index * 80}>
                <article className="pricing-v2-story-card">
                  <span>{String(index + 1).padStart(2, "0")}</span>
                  <h3>{title}</h3>
                  <p>{text}</p>
                </article>
              </Reveal>
            ))}
          </div>
        </div>
      </section>

      <section className="pricing-v2-compare">
        <div className="pricing-v2-container">
          <Reveal>
            <div className="pricing-v2-section-head">
              <span className="pricing-v2-pill">Compare plans</span>
              <h2>See exactly what each plan unlocks.</h2>
              <p>
                Compare production limits, Brand Kits, optimization, and the
                Performance Intelligence capabilities included with Pro and
                Business.
              </p>
            </div>
          </Reveal>

          <Reveal delay={100}>
            <div className="pricing-v2-table-shell">
              <table className="pricing-v2-table">
                <thead>
                  <tr>
                    <th>Feature</th>
                    {TIERS.map((tier) => (
                      <th key={tier.id}>{tier.name}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {COMPARISON_ROWS.map(([label, ...values]) => (
                    <tr key={label}>
                      <td>{label}</td>
                      {values.map((value, index) => (
                        <td key={`${label}-${TIERS[index].id}`}>
                          <CheckCell value={value} />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Reveal>
        </div>
      </section>

      <section className="pricing-v2-faq">
        <div className="pricing-v2-container pricing-v2-faq-inner">
          <Reveal>
            <div className="pricing-v2-section-head">
              <span className="pricing-v2-pill">FAQ</span>
              <h2>Questions before you get started?</h2>
              <p>
                Everything you need to know about usage, billing, storage, and plan changes.
              </p>
            </div>
          </Reveal>

          <div className="pricing-v2-faq-list">
            {FAQS.map((item, index) => (
              <Reveal key={item.question} delay={index * 55}>
                <details className="pricing-v2-faq-item">
                  <summary>
                    <span>{item.question}</span>
                    <i aria-hidden="true">+</i>
                  </summary>
                  <p>{item.answer}</p>
                </details>
              </Reveal>
            ))}
          </div>
        </div>
      </section>

      <section className="pricing-v2-final">
        <div className="pricing-v2-final-light" aria-hidden="true" />

        <div className="pricing-v2-container pricing-v2-final-inner">
          <Reveal>
            <span className="pricing-v2-final-pill">Ready to create better ads?</span>

            <h2>Turn your next campaign into a smarter creative decision.</h2>

            <p>
              Discover campaign opportunities, learn from real advertising performance,
              and create your next image or video ad in one connected platform.
            </p>

            <div className="pricing-v2-final-actions">
              {showTrial && (
                <MarketingButton size="lg" className="pricing-v2-final-primary" onClick={() => openTier(TIERS.find((tier) => tier.id === "pro_monthly"), true)}>
                  Start 10-Day Pro Trial
                </MarketingButton>
              )}
              <MarketingButton
                href="/login"
                size="lg"
                className={showTrial ? "pricing-v2-final-secondary" : "pricing-v2-final-primary"}
              >
                Start free
              </MarketingButton>

              <MarketingButton
                href="/platform"
                size="lg"
                variant="secondary"
                className="pricing-v2-final-secondary"
              >
                Explore the platform
              </MarketingButton>
            </div>
            {showTrial && <p className="pricing-v2-final-trial-note">Eligible new subscribers only. Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends.</p>}
          </Reveal>
        </div>
      </section>
      <CreditPackModal open={creditPacksOpen} onClose={() => setCreditPacksOpen(false)} returnPath="/pricing" />
    </main>
  );
}







