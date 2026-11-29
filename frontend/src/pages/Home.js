import React from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../AuthProvider";
import useProTrialEligibility from "../hooks/useProTrialEligibility";
import "./Home.css";

import Hero from "../components/marketing/hero/Hero";
import Workflow from "../components/marketing/workflow/Workflow";
import CreativeProof from "../components/marketing/creative-proof/CreativeProof";
import PlatformShowcase from "../components/marketing/platform/PlatformShowcase";
import ResultsSection from "../components/marketing/results/ResultsSection";
import TrustFoundation from "../components/marketing/trust/TrustFoundation";
import PricingPreview from "../components/marketing/pricing/PricingPreview";
import FinalCTA from "../components/marketing/cta/FinalCTA";
import Reveal from "../components/motion/Reveal";


export default function Home() {
  const navigate = useNavigate();
  const { currentUser, stripe, profileLoading } = useAuth();
  const eligibility = useProTrialEligibility(currentUser, profileLoading, stripe);
  const showTrial = !currentUser || eligibility.eligible;
  const openProTrial = () => {
    const destination = {
      pathname: "/subscribe",
      search: "?upgrade=1&tier=pro_monthly&freeTrial=1",
    };
    if (currentUser) {
      navigate(destination);
    } else {
      navigate("/login", { state: { from: destination } });
    }
  };
  const trialProps = { showTrial, onStartTrial: openProTrial };
  return (
    <main className="home-page home-v2">
      
      <Hero {...trialProps} />

      <Reveal delay={100}>
        <CreativeProof />
      </Reveal>

      <Reveal delay={100}>
        <Workflow />
      </Reveal>

      <Reveal delay={100}>
        <PlatformShowcase />
      </Reveal>

      <Reveal delay={100}>
        <ResultsSection />
      </Reveal>

      <Reveal delay={100}>
        <PricingPreview {...trialProps} />
      </Reveal>

      <Reveal delay={100}>
        <TrustFoundation />
      </Reveal>

      <Reveal delay={100}>
        <FinalCTA {...trialProps} />
      </Reveal>
    </main>
  );
}
