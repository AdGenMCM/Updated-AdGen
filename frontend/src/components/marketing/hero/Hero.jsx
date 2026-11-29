import React from "react";
import "./Hero.css";

import Section from "../layout/Section";
import MarketingButton from "../actions/MarketingButton";

import { trackEvent } from "../../../analytics/tracking";

export default function Hero({ showTrial = false, onStartTrial }) {
  return (
    <Section
      size="xl"
      container="wide"
      align="center"
      className="adgen-marketing-hero"
    >
      <div className="adgen-marketing-hero-bg" />

      <div className="adgen-marketing-hero-content">
        <p className="adgen-marketing-hero-eyebrow">
          THE CONNECTED ADVERTISING INTELLIGENCE PLATFORM
        </p>

        <h1>
          <span className="marketing-hero-line marketing-hero-line-primary">
            Create better ads.
          </span>

          <span className="marketing-hero-line marketing-hero-line-secondary">
            Make smarter campaign decisions.
          </span>
        </h1>

        <p className="adgen-marketing-hero-description">
          Connect your Google Ads and Meta Ads accounts, discover what is driving performance, and turn real campaign insights into your next image or video ad.
        </p>

        <p className="adgen-marketing-hero-description-small">
          Campaign Intelligence identifies what deserves attention. Performance Intelligence uses qualified results to guide future creative. Explore both on Pro.
        </p>

        <div className="adgen-marketing-hero-actions">
          {showTrial && (
            <MarketingButton size="lg" onClick={onStartTrial}>
              Start 10-Day Pro Trial
            </MarketingButton>
          )}
          <MarketingButton
            href="/subscribe"
            variant={showTrial ? "secondary" : "primary"}
            size="lg"
            onClick={() =>
              trackEvent("start_free_click", {
                location: "home_hero",
              })
            }
          >
            Start Free
          </MarketingButton>

          <MarketingButton href="/platform" size="lg" variant="secondary">
            Explore the platform
          </MarketingButton>
        </div>
        {showTrial && (
          <p className="adgen-marketing-hero-description-small adgen-trial-disclosure">
            Eligible new subscribers only. Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends.
          </p>
        )}
        <p className="adgen-marketing-hero-description-small adgen-free-disclosure">Free plan: 2 lifetime image generations · 1 lifetime video credit · No credit card required</p>
        <div
          className="adgen-marketing-hero-proof"
          aria-label="ADGen platform benefits"
        >
          <span>
            <i aria-hidden="true" />
            Campaign Intelligence
          </span>

          <span>
            <i aria-hidden="true" />
            Performance Intelligence on Pro
          </span>

          <span>
            <i aria-hidden="true" />
            Brand-aware image, video, and copy
          </span>
        </div>
      </div>

    </Section>
  );
}