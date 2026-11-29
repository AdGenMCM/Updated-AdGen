import React from "react";
import "./PricingPreview.css";

import Section from "../layout/Section";
import SectionHeader from "../typography/SectionHeader";
import MarketingButton from "../actions/MarketingButton";
import Stagger from "../../motion/Stagger";
import TiltCard from "../../motion/TiltCard";

const plans = [
  {
    name: "Free",
    price: "$0",
    suffix: "",
    text:
      "Create your first image and video assets with no credit card required.",
    features: [
      "2 lifetime image generations",
      "1 lifetime video credit",
      "No credit card required",
    ],
    badge: "Start free",
  },
  {
    name: "Pro",
    price: "$79.99",
    suffix: "/mo",
    text:
      "Connect both ad platforms, identify campaign opportunities, and guide future creative with qualified performance data.",
    features: [
      "100 image generations",
      "14 video credits",
      "20 Optimizer runs",
      "Campaign Intelligence and Performance Intelligence",
      "Unified Reporting",
    ],
    featured: true,
    badge: "Recommended",
  },
  {
    name: "Business",
    price: "$199.99",
    suffix: "/mo",
    text:
      "For teams and agencies managing higher-volume, multi-brand creative workflows.",
    features: [
      "Everything in Pro",
      "250 image generations",
      "32 video credits",
      "75 Optimizer runs",
      "10 Brand Kits",
      "Priority Support and Generation",
    ],
  },
];

export default function PricingPreview({ showTrial = false, onStartTrial }) {
  return (
    <Section
      size="lg"
      container="wide"
      className="adgen-pricing-preview"
    >
      <SectionHeader
        align="center"
        eyebrow="Plans for better advertising"
        title="Discover what your campaigns can teach you."
        description="Start with creative generation. Starter adds one advertising platform and 3 Campaign Intelligence analyses per billing cycle. Pro and Business connect both platforms and unlock Performance Intelligence and Unified Reporting."
      />

      <Stagger
        className="adgen-pricing-grid"
        childClassName="pricing-item"
        delay={90}
      >
        {plans.map((plan) => (
          <TiltCard
            key={plan.name}
            maxTilt={1}
            maxMove={1.5}
          >
            <article
              className={`adgen-pricing-card ${
                plan.featured ? "featured" : ""
              }`}
            >
              {plan.badge && (
                <div className="adgen-plan-badge">
                  {plan.name === "Pro" && showTrial ? "10-day free trial" : plan.badge}
                </div>
              )}

              <h3>{plan.name}</h3>

              <div className="adgen-plan-price">
                {plan.price}
                {plan.suffix && <span>{plan.suffix}</span>}
              </div>

              <p>{plan.text}</p>

              <ul>
                {plan.features.map((feature) => (
                  <li key={feature}>{feature}</li>
                ))}
              </ul>
              {plan.name === "Pro" && showTrial && (
                <div className="adgen-preview-trial">
                  <MarketingButton size="lg" onClick={onStartTrial}>
                    Start 10-Day Pro Trial
                  </MarketingButton>
                  <p>Eligible new subscribers only. Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends.</p>
                  <p>Trial includes 5 images, 1 video credit, 3 Optimizer runs, 10 campaign analyses, 1 Brand Kit and 2 GB storage. Paid limits above unlock after successful payment.</p>
                </div>
              )}
            </article>
          </TiltCard>
        ))}
      </Stagger>

      <div className="adgen-pricing-actions">
        <MarketingButton href="/subscribe" size="lg" variant={showTrial ? "secondary" : "primary"}>
          Start free
        </MarketingButton>

        <MarketingButton
          href="/pricing"
          size="lg"
          variant="secondary"
        >
          View all plans
        </MarketingButton>
      </div>

      <p className="adgen-pricing-credit-note">
        Need more generations? Purchase additional non-expiring Image or Video
        credits anytime without changing your plan.
      </p>
    </Section>
  );
}