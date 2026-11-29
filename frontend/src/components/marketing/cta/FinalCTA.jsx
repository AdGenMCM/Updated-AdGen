import React from "react";
import "./FinalCTA.css";

import Section from "../layout/Section";
import MarketingButton from "../actions/MarketingButton";

import { trackEvent } from "../../../analytics/tracking";

export default function FinalCTA({ showTrial = false, onStartTrial }) {
  return (
    <Section
      size="xl"
      container="standard"
      align="center"
      className="adgen-final-cta"
    >
      <p className="adgen-final-eyebrow">
        Create. Analyze. Improve.
      </p>

      <h2>Your next campaign starts with what you have already learned.</h2>

      <p className="adgen-final-copy">
        Find campaign improvement opportunities, understand the patterns behind your strongest creative, and put that knowledge to work in your next image or video ad.
      </p>

      <div className="adgen-final-proof">
        <span>
          <i aria-hidden="true" />
          Brand-aware generation
        </span>

        <span>
          <i aria-hidden="true" />
          One organized creative workspace
        </span>

        <span>
          <i aria-hidden="true" />
          Performance Intelligence on Pro
        </span>
      </div>

      <div className="adgen-final-actions">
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
              location: "home_final_cta",
            })
          }
        >
          Start free
        </MarketingButton>

        <MarketingButton href="/platform" size="lg" variant="secondary">
          Explore the platform
        </MarketingButton>
      </div>
      {showTrial && (
        <p className="adgen-final-trial-note">
          Eligible new subscribers only. Card required. $0 subscription charge today, then $79.99/month plus applicable tax unless canceled before the trial ends.
        </p>
      )}
    </Section>
  );
}