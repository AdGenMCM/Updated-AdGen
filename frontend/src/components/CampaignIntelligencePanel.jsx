import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useWorkspace } from "../context/WorkspaceContext";
import { auth } from "../firebaseConfig";
import AdDateRangePicker from "./AdDateRangePicker";
import { dateRangeLabel } from "./adDateRanges";
import { integrationError, reconnectMessage } from "../services/adIntegrationErrors";
import { connectGoogleAds } from "../services/googleAdsService";
import { connectMetaAds } from "../services/metaAdsService";
import "./CampaignIntelligencePanel.css";
import { REVIEW_FILTERS, PAGE_SIZE, filterCampaigns, paginateCampaigns, buildPriorities, isHistorical } from "./campaignReviewView";

const API_BASE = (process.env.REACT_APP_API_BASE_URL || "http://localhost:8000").trim();

function titleCase(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function timeLabel(value) {
  if (!value) return "just now";
  const date = new Date(Number(value) * 1000);
  return Number.isNaN(date.getTime()) ? "just now" : date.toLocaleString();
}

function actionLevelLabel(value) {
  const labels = {
    do_now: "Do this now",
    test: "Consider testing",
    review: "Review first",
    monitor: "Monitor for now",
  };
  return labels[value] || "Review first";
}

async function authorizedFetch(path, options = {}) {
  const user = auth.currentUser;
  if (!user) throw new Error("You must be logged in.");
  const token = await user.getIdToken(true);
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(
      typeof body?.detail === "string"
        ? body.detail
        : body?.detail?.message || "Could not prepare Campaign Intelligence."
    );
  }
  return body;
}

export default function CampaignIntelligencePanel({ dateRange: initialDateRange = "LAST_30_DAYS", fixedPlatform = null, onDateRangeChange }) {
  const { refreshWorkspace } = useWorkspace() || {};
  const [briefing, setBriefing] = useState(null);
  const [quota, setQuota] = useState(null);
  const refreshQuota = async () => {
    try { const data = await authorizedFetch("/me/entitlements"); setQuota(data?.usage?.campaignAnalyses || null); } catch { /* Backend remains authoritative. */ }
  };
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [expandedId, setExpandedId] = useState(null);
  const [expandedAssessmentId, setExpandedAssessmentId] = useState(null);
  const [timelineOpen, setTimelineOpen] = useState(false);
  const [reviewSearch, setReviewSearch] = useState("");
  const [reviewStatus, setReviewStatus] = useState("active");
  const [reviewPlatform, setReviewPlatform] = useState("all");
  const [reviewPage, setReviewPage] = useState(1);
  const reviewHeadingRef = useRef(null);
  const [timelineFilter, setTimelineFilter] = useState("all");
  const [pendingDates, setPendingDates] = useState(false);
  const [dateRange, setDateRange] = useState(initialDateRange || "LAST_30_DAYS");
  const loadSequence = useRef(0);
  const [platformFilter, setPlatformFilter] = useState(fixedPlatform || "all");
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisStage, setAnalysisStage] = useState("");
  const [platformResults, setPlatformResults] = useState([]);
  const [analysisWarning, setAnalysisWarning] = useState("");
  const findingDrawerRef = useRef(null);

  const load = async ({ quiet = false } = {}) => {
    const sequence = ++loadSequence.current;
    if (!quiet) setLoading(true);
    setError("");
    try {
      const body = await authorizedFetch(
        `/campaign-intelligence/briefing?date_range=${encodeURIComponent(dateRange)}&platforms=${encodeURIComponent(platformFilter)}`
      );
      if (sequence !== loadSequence.current) return;
      setBriefing(body || {});
      await refreshQuota();
      setExpandedId(null);
      setExpandedAssessmentId(null);
      const historyBody = await authorizedFetch("/campaign-intelligence/history?limit=30");
      setHistory(Array.isArray(historyBody?.items) ? historyBody.items : []);
    } catch (err) {
      if (sequence !== loadSequence.current) return;
      setBriefing(null);
      setError(err?.message || "Could not prepare Campaign Intelligence.");
    } finally {
      if (!quiet && sequence === loadSequence.current) setLoading(false);
    }
  };

  const analyzeCampaigns = async () => {
    if (analyzing || loading || pendingDates || (quota?.cap != null && quota.remaining <= 0)) return;
    ++loadSequence.current;
    setAnalyzing(true);
    setAnalysisWarning("");
    setError("");
    setPlatformResults([]);

    try {
      setAnalysisStage(platformFilter === "google_ads" ? "Refreshing Google Ads…" : platformFilter === "meta_ads" ? "Refreshing Meta Ads…" : "Refreshing Google and Meta…");
      const result = await authorizedFetch("/campaign-intelligence/analyze", {
        method: "POST",
        body: JSON.stringify({ dateRange, platforms: platformFilter }),
      });

      setPlatformResults(Array.isArray(result?.platformResults) ? result.platformResults : []);
      setAnalysisStage("Building campaign briefing…");
      if (result?.briefing) {
        setBriefing(result.briefing);
        setExpandedId(null);
        setExpandedAssessmentId(null);
      }
      if (result?.partial) {
        const failures = (result?.platformResults || [])
          .filter((item) => item.status === "error" || item.status === "skipped")
          .map((item) => {
            const label = item.platform === "google_ads" ? "Google Ads" : "Meta Ads";
            return `${label}: ${item.status === "skipped" ? "Connect an advertising account in Insights to include this platform." : integrationError(label, 502, item.message)}`;
          });
        setAnalysisWarning(failures.join(" · "));
      }
      const historyBody = await authorizedFetch("/campaign-intelligence/history?limit=30");
      setHistory(Array.isArray(historyBody?.items) ? historyBody.items : []);
      setAnalysisStage(result?.briefing ? "Analysis complete" : "Analysis could not be completed");
    } catch (err) {
      setError(err?.message || "Could not analyze campaigns.");
    } finally {
      await refreshQuota();
      void refreshWorkspace?.();
      setAnalyzing(false);
      window.setTimeout(() => setAnalysisStage(""), 2500);
    }
  };

  useEffect(() => {
    setPlatformResults([]);
    setAnalysisWarning("");
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dateRange, platformFilter]);

  useEffect(() => {
    if (initialDateRange) setDateRange(initialDateRange);
  }, [initialDateRange]);

  useLayoutEffect(() => {
    if (!expandedId) return;

    const drawer = findingDrawerRef.current;
    if (!drawer) return;

    drawer.scrollTop = 0;
    drawer.scrollTo({
      top: 0,
      left: 0,
      behavior: "auto",
    });
  }, [expandedId]);

  useEffect(() => {
    if (!expandedId) return undefined;

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, [expandedId]);

  const findings = useMemo(
    () => (Array.isArray(briefing?.findings) ? briefing.findings : []),
    [briefing]
  );

  const campaignAssessments = useMemo(
    () => (Array.isArray(briefing?.campaignAssessments) ? briefing.campaignAssessments : []),
    [briefing]
  );

  const availableReviewPlatforms = useMemo(() => {
    const platforms = new Set(campaignAssessments.map((item) => item.platform));
    return ["google_ads", "meta_ads"].filter((platform) => platforms.has(platform));
  }, [campaignAssessments]);
  const filteredCampaigns = useMemo(() => filterCampaigns(campaignAssessments, {
    search: reviewSearch, status: reviewStatus, platform: reviewPlatform,
  }), [campaignAssessments, reviewSearch, reviewStatus, reviewPlatform]);
  const review = useMemo(() => paginateCampaigns(filteredCampaigns, reviewPage), [filteredCampaigns, reviewPage]);
  const priorities = useMemo(() => buildPriorities(briefing?.topRecommendation, campaignAssessments, findings), [briefing, campaignAssessments, findings]);
  const historicalCount = useMemo(() => campaignAssessments.filter(isHistorical).length, [campaignAssessments]);
  const findingById = useMemo(() => new Map(findings.map((finding) => [finding.id, finding])), [findings]);

  // Review controls only change local presentation; they never request an analysis.
  useEffect(() => {
    setReviewSearch("");
    setReviewStatus("active");
    setReviewPlatform("all");
    setReviewPage(1);
    setExpandedAssessmentId(null);
    setTimelineOpen(false);
  }, [briefing]);

  const updateReview = (setter, value) => {
    setter(value);
    setReviewPage(1);
    setExpandedAssessmentId(null);
  };

  const changeReviewPage = (page) => {
    setReviewPage(page);
    setExpandedAssessmentId(null);
    reviewHeadingRef.current?.scrollIntoView({ block: "start", behavior: "auto" });
  };

  const openCampaignReview = (id) => {
    const all = filterCampaigns(campaignAssessments, { status: "all", platform: "all", search: "" });
    const index = all.findIndex((item) => item.id === id);
    if (index < 0) return;
    setReviewSearch("");
    setReviewStatus("all");
    setReviewPlatform("all");
    setReviewPage(Math.floor(index / PAGE_SIZE) + 1);
    setExpandedAssessmentId(id);
    reviewHeadingRef.current?.scrollIntoView({ block: "start", behavior: "auto" });
  };

  const filteredHistory = useMemo(() => {
    if (timelineFilter === "all") return history;
    return history.filter((item) =>
      (item.findings || []).some(
        (finding) =>
          finding.category === timelineFilter || finding.platform === timelineFilter
      )
    );
  }, [history, timelineFilter]);

  if (loading) {
    return <div className="ci-state">Preparing your campaign briefing…</div>;
  }

  if (error && !briefing) {
    return (
      <section className="ci-panel">
        <div className="ci-error">{error}</div>
        <button type="button" className="ci-refresh" onClick={load}>
          Try again
        </button>
      </section>
    );
  }

  const health = briefing?.health || {};
  const hasCompletedAnalysis = Boolean(briefing?.generatedAt);

  return (
    <section className="ci-panel">
      {error && <div role="alert" className="ci-error">{error}</div>}
      <section className="ci-analysisControl">
        <div className="ci-analysisControlIntro">
          <span>Analyze my campaigns</span>
          <strong>Choose your date range and platforms</strong>
          <p>Each new analysis refreshes campaign data. Filtering and browsing these results uses no additional analyses.</p>
          {quota?.cap != null && <p aria-live="polite"><strong>{quota.remaining} of {quota.cap} campaign analyses remaining</strong> {quota.periodSource === "pro_trial" ? "for this trial" : "this billing cycle"}.{quota.remaining <= 0 && " You can still review previous analyses."}</p>}
        </div>

        <div className="ci-analysisFields">
          <AdDateRangePicker onPendingChange={setPendingDates} label="Lookback" value={dateRange} disabled={analyzing || loading} onChange={next => {
            setDateRange(next);
            onDateRangeChange?.(next);
          }} />

          <label>
            <span>Platforms</span>
            <select value={platformFilter} onChange={(event) => setPlatformFilter(event.target.value)} disabled={analyzing || !!fixedPlatform}>
              {!fixedPlatform && <option value="all">Google + Meta</option>}
              {(!fixedPlatform || fixedPlatform === "google_ads") && <option value="google_ads">Google only</option>}
              {(!fixedPlatform || fixedPlatform === "meta_ads") && <option value="meta_ads">Meta only</option>}
            </select>
          </label>

          <button type="button" className="ci-analyzeButton" onClick={analyzeCampaigns} disabled={analyzing || loading || pendingDates || (quota?.cap != null && quota.remaining <= 0)}>
            {analyzing
              ? "Analyzing campaigns…"
              : hasCompletedAnalysis
              ? "Reanalyze Campaigns"
              : "Analyze Campaigns"}
          </button>
        </div>

        {(analysisStage || platformResults.length > 0) && (
          <div className="ci-analysisProgress" aria-live="polite">
            {analysisStage && <strong>{analysisStage}</strong>}
            <div>
              {platformResults.map((item) => (
                <span key={item.platform} className={item.status}>
                  {item.status === "success" ? "✓" : item.status === "error" ? "!" : "○"} {item.platform === "google_ads" ? "Google Ads" : "Meta Ads"}
                </span>
              ))}
            </div>
          </div>
        )}
        {analysisWarning && <div className="ci-analysisWarning">{analysisWarning}
          {platformResults.filter(item => item.status === "error" && integrationError(item.platform === "google_ads" ? "Google Ads" : "Meta Ads", 502, item.message) === reconnectMessage(item.platform === "google_ads" ? "Google Ads" : "Meta Ads")).map(item => <button key={item.platform} type="button" className="ci-analyzeButton" onClick={async () => {
            try { await (item.platform === "google_ads" ? connectGoogleAds() : connectMetaAds()); }
            catch (err) { setError(err?.message || "Could not reconnect. Try again from Insights."); }
          }}>Reconnect {item.platform === "google_ads" ? "Google Ads" : "Meta Ads"}</button>)}
        </div>}
      </section>

      <header className="ci-header ci-overviewHeader">
        <div>
          <span className="ci-eyebrow">Read-only campaign briefing</span>
          <h3>{briefing?.headline || "Your campaign briefing"}</h3>
          <p>{briefing?.summary}</p>
        </div>
      </header>

      <div className="ci-compactMeta" aria-label="Analysis details">
        <span>{dateRangeLabel(briefing?.dateRange || dateRange)}</span>
        <span>{Array.isArray(briefing?.platformsAnalyzed) && briefing.platformsAnalyzed.length
          ? briefing.platformsAnalyzed.join(" + ") : "No platforms reviewed"}</span>
        <span>{briefing?.campaignsAnalyzed ?? campaignAssessments.length} campaigns reviewed</span>
        <span>{Number(briefing?.analysisMetadata?.impressionsReviewed || 0).toLocaleString()} impressions</span>
        <span>{titleCase(health.confidence || briefing?.executiveBriefing?.confidence || "Learning")} confidence</span>
        <span>{hasCompletedAnalysis ? `Last analyzed ${timeLabel(briefing.generatedAt)}` : "Not yet analyzed"}</span>
      </div>

      <section className="ci-healthOverview" aria-label="Campaign health overview">
        <div className="ci-overviewSectionHead">
          <h4>Campaign health overview</h4>
          <span className={`ci-campaignStatus ${health.status || "learning"}`}>{health.label || "Learning"}</span>
        </div>
        <div className="ci-healthTiles">
          {[
            ["priority", "Priority", health.priorityCampaigns],
            ["attention", "Needs attention", health.attentionCampaigns],
            ["opportunity", "Opportunities", health.opportunities],
            ["healthy", "Healthy", health.healthy],
            ["learning", "Learning", health.learning],
            ["historical", "Paused / ended", Number(health.paused || 0) + Number(health.ended || 0)],
          ].map(([status, label, count]) => (
            <button key={status} type="button" className={`ci-healthTile ${status}`}
              aria-pressed={reviewStatus === status} disabled={!campaignAssessments.length}
              onClick={() => {
                updateReview(setReviewStatus, reviewStatus === status ? "active" : status);
                setReviewSearch(""); setReviewPlatform("all");
                reviewHeadingRef.current?.scrollIntoView({ block: "start", behavior: "auto" });
              }}>
              <strong>{count || 0}</strong><span>{label}</span>
            </button>
          ))}
        </div>
      </section>

      {!!priorities.length && (
        <section className="ci-priorities" aria-label="Recommended actions">
          <div className="ci-overviewSectionHead">
            <h4>{priorities.length > 1 ? `Your top ${priorities.length} priorities` : "Recommended next step"}</h4>
            <span>Based on available evidence</span>
          </div>
          {priorities.map((item, index) => (
            <article key={item.key} className={`ci-priorityCard ${item.actionLevel || "review"}`}>
              <span className="ci-priorityNumber" aria-hidden="true">{index + 1}</span>
              <div className="ci-priorityContent">
                <div className="ci-priorityMeta">
                  <span>{[item.campaignName, item.platformLabel].filter(Boolean).join(" · ") || "Account overview"}</span>
                  <span>{actionLevelLabel(item.actionLevel)} · {titleCase(item.confidence || "low")} confidence</span>
                </div>
                <h5>{item.title || "Review campaign performance"}</h5>
                <p>{item.action}</p>
                {(item.why || item.watchNext) && (
                  <details className="ci-priorityExplanation">
                    <summary>Why this action &amp; what to watch</summary>
                    {item.why && <p><strong>Why:</strong> {item.why}</p>}
                    {item.watchNext && <p><strong>Watch next:</strong> {item.watchNext}</p>}
                  </details>
                )}
                {item.findingId && findingById.has(item.findingId) ? (
                  <button type="button" className="ci-topRecommendationEvidence" onClick={() => setExpandedId(item.findingId)}>View detailed finding →</button>
                ) : item.assessmentId ? (
                  <button type="button" className="ci-topRecommendationEvidence" onClick={() => openCampaignReview(item.assessmentId)}>Review this campaign →</button>
                ) : null}
              </div>
            </article>
          ))}
        </section>
      )}
      {!!campaignAssessments.length && (
        <section className="ci-campaignBreakdown">
          <div className="ci-campaignBreakdownHeader" ref={reviewHeadingRef}>
            <div>
              <span>Campaign review</span>
              <strong>Find the campaigns that need attention</strong>
              <p>Highest priority first. Open a campaign for recommendations and supporting data.</p>
            </div>
            <span className="ci-campaignCount">{campaignAssessments.length} analyzed</span>
          </div>
          <div className="ci-reviewFilters">
            <label className="ci-reviewSearch"><span>Search campaigns</span>
              <input type="search" placeholder="Search by campaign name…" value={reviewSearch}
                onChange={(event) => updateReview(setReviewSearch, event.target.value)} />
            </label>
            <label><span>Campaign health</span>
              <select value={reviewStatus} onChange={(event) => updateReview(setReviewStatus, event.target.value)}>
                {REVIEW_FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {availableReviewPlatforms.length > 1 && <label><span>Platform</span>
              <select value={reviewPlatform} onChange={(event) => updateReview(setReviewPlatform, event.target.value)}>
                <option value="all">All platforms</option>
                <option value="google_ads">Google Ads</option>
                <option value="meta_ads">Meta Ads</option>
              </select>
            </label>}
          </div>
          <div className="ci-reviewResults" aria-live="polite">
            <span>{review.total ? `Showing ${review.start + 1}–${review.end} of ${review.total}` : "0 matching campaigns"}</span>
            {reviewStatus === "active" && historicalCount > 0 && (
              <button type="button" onClick={() => updateReview(setReviewStatus, "historical")}>View {historicalCount} paused / ended</button>
            )}
            {(reviewStatus !== "active" || reviewSearch || reviewPlatform !== "all") && (
              <button type="button" onClick={() => { updateReview(setReviewStatus, "active"); setReviewSearch(""); setReviewPlatform("all"); }}>Reset filters</button>
            )}
          </div>
          {!review.total && <div className="ci-reviewEmpty">No campaigns match these filters. {historicalCount > 0 ? "Paused and ended campaigns remain available in the health filter." : "Try a different search or health filter."}</div>}
          <div className="ci-campaignAssessmentList">
            {review.items.map((assessment) => {
              const assessmentExpanded = expandedAssessmentId === assessment.id;
              const relatedIds = (assessment.findingIds || []).filter((id) => findingById.has(id));
              return (
                <article
                  key={assessment.id}
                  className={`ci-campaignAssessment ${assessment.status || "learning"}`}
                >
                  <button
                    type="button"
                    className="ci-campaignAssessmentTop"
                    onClick={() =>
                      setExpandedAssessmentId(assessmentExpanded ? null : assessment.id)
                    }
                    aria-expanded={assessmentExpanded}
                  >
                    <span className={`ci-campaignStatus ${assessment.status || "learning"}`}>
                      {assessment.statusLabel || titleCase(assessment.status)}
                    </span>
                    <span className="ci-campaignAssessmentCopy">
                      <small>
                        {assessment.platformLabel}
                        {assessment.campaignDeliveryStatus &&
                          assessment.campaignDeliveryStatus !== "unknown" && (
                            <>
                              {" · "}
                              <span className={`ci-deliveryInline ${assessment.campaignDeliveryStatus}`}>
                                {assessment.campaignDeliveryLabel || titleCase(assessment.campaignDeliveryStatus)}
                              </span>
                            </>
                          )}
                      </small>
                      <strong title={assessment.campaignName}>{assessment.campaignName}</strong>
                      <span className="ci-assessmentSummary">{assessment.summary}</span>
                    </span>
                    <span className={`ci-confidence ${assessment.confidence || "low"}`}>
                      {titleCase(assessment.confidence || "low")} confidence
                    </span>
                    <span className="ci-expandLabel">
                      {assessmentExpanded
                        ? "Close review"
                        : assessment.isActive === false
                        ? "Review historical analysis"
                        : "Review this campaign"}
                    </span>
                  </button>

                  {assessmentExpanded && (
                    <div className="ci-campaignAssessmentDetails">
                      <div className="ci-campaignAssessmentHeadline">
                        <span>
                          {assessment.isActive === false
                            ? "Historical campaign analysis"
                            : "Campaign conclusion"}
                        </span>
                        <strong>{assessment.headline}</strong>
                      </div>

                      <div className={`ci-campaignNextAction ${assessment.actionLevel || "review"}`}>
                        <div className="ci-campaignNextActionLabel">
                          <span>
                            {assessment.isActive === false
                              ? "Historical reference"
                              : actionLevelLabel(assessment.actionLevel)}
                          </span>
                          <strong>
                            {assessment.isActive === false
                              ? "No action required while inactive"
                              : "If you change one thing, start here"}
                          </strong>
                        </div>

                        <div className="ci-campaignNextActionBody">
                          <div>
                            <span>What to do</span>
                            <p>
                              {assessment.recommendedAction ||
                                "Review the supporting evidence before making a campaign change."}
                            </p>
                          </div>
                          <div>
                            <span>Why this action</span>
                            <p>
                              {assessment.whyThisAction ||
                                "ADGen is prioritizing one measured decision based on the available campaign evidence."}
                            </p>
                          </div>
                          <div>
                            <span>What to watch next</span>
                            <p>
                              {assessment.watchNext ||
                                "Monitor the affected performance metric together with conversions and spend after any change."}
                            </p>
                          </div>
                        </div>
                      </div>

                      {!!assessment.evidence?.length && (
                        <div className="ci-campaignEvidence">
                          {assessment.evidence.map((item) => (
                            <div key={`${assessment.id}-${item.label}`}>
                              <small>{item.label}</small>
                              <strong>{item.value}</strong>
                            </div>
                          ))}
                        </div>
                      )}

                      <div className="ci-campaignAssessmentGrid">
                        <div className="ci-campaignAssessmentSection positive">
                          <span>What is working</span>
                          {assessment.strengths?.length ? (
                            <ul>
                              {assessment.strengths.map((item) => (
                                <li key={`${assessment.id}-strength-${item}`}>{item}</li>
                              ))}
                            </ul>
                          ) : (
                            <p>No positive conclusion is strong enough yet.</p>
                          )}
                        </div>

                        <div className="ci-campaignAssessmentSection concern">
                          <span>What needs attention</span>
                          {assessment.concerns?.length ? (
                            <ul>
                              {assessment.concerns.map((item) => (
                                <li key={`${assessment.id}-concern-${item}`}>{item}</li>
                              ))}
                            </ul>
                          ) : (
                            <p>No material campaign issue crossed the current thresholds.</p>
                          )}
                        </div>

                        <div className="ci-campaignAssessmentSection test">
                          <span>What to consider next</span>
                          <ul>
                            {(assessment.opportunities || []).map((item) => (
                              <li key={`${assessment.id}-opportunity-${item}`}>{item}</li>
                            ))}
                          </ul>
                        </div>
                      </div>

                      {relatedIds.length > 0 && (
                        <div className="ci-relatedFindings">
                          <div className="ci-relatedFindingsHeader">
                            <span>Why ADGen flagged this campaign</span>
                            <strong>
                              Review {relatedIds.length} available detailed finding{relatedIds.length === 1 ? "" : "s"}
                            </strong>
                          </div>

                          <div className="ci-relatedFindingsList">
                            {relatedIds.map((findingId) => {
                              const relatedFinding = findingById.get(findingId);

                              if (!relatedFinding) return null;

                              return (
                                <button
                                  key={`${assessment.id}-${findingId}`}
                                  type="button"
                                  className="ci-relatedFindingButton"
                                  onClick={() => setExpandedId(findingId)}
                                >
                                  <span>{titleCase(relatedFinding.category)}</span>
                                  <strong>{relatedFinding.title}</strong>
                                  <small>
                                    View Detailed Finding →
                                  </small>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}
                      {(assessment.findingIds || []).length > relatedIds.length && (
                        <p className="ci-reviewAvailability">This briefing includes a limited set of detailed findings. The campaign conclusion, recommendation and available evidence above are still available.</p>
                      )}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
          {review.pageCount > 1 && <nav className="ci-reviewPagination" aria-label="Campaign review pages">
            <button type="button" disabled={review.page <= 1} onClick={() => changeReviewPage(review.page - 1)}>← Previous</button>
            <span>Page {review.page} of {review.pageCount}</span>
            <button type="button" disabled={review.page >= review.pageCount} onClick={() => changeReviewPage(review.page + 1)}>Next →</button>
          </nav>}
        </section>
      )}

      <details className="ci-additionalIntelligence">
        <summary>
          <div>
            <span>Additional Intelligence</span>
            <strong>Analyst briefing, campaign memory, cross-platform signals, and creative context</strong>
          </div>
          <small>Open supporting analysis</small>
        </summary>
        <div className="ci-additionalIntelligenceBody">
      {briefing?.executiveBriefing && (
        <section className="ci-analystBriefing">
          <div className="ci-analystBriefingTop">
            <div>
              <span>AI analyst briefing</span>
              <h4>{briefing.executiveBriefing.greeting || "Campaign briefing"}</h4>
              <p>{briefing.executiveBriefing.overview}</p>
            </div>
            <small>{briefing.executiveBriefing.estimatedReviewTime || "30–60 seconds"}</small>
          </div>

          <div className="ci-briefingColumns">
            <div>
              <span>What changed</span>
              {(briefing.executiveBriefing.whatChanged || []).map((item, index) => (
                <p key={`changed-${index}`}><strong>{item.campaignName || "Account"}</strong>{item.text ? ` — ${item.text}` : ""}</p>
              ))}
            </div>
            <div>
              <span>What is working</span>
              {(briefing.executiveBriefing.whatIsWorking || []).length ? (
                (briefing.executiveBriefing.whatIsWorking || []).map((item, index) => (
                  <p key={`working-${index}`}><strong>{item.campaignName || "Account"}</strong>{item.text ? ` — ${item.text}` : ""}</p>
                ))
              ) : <p>No positive conclusion is strong enough yet.</p>}
            </div>
            <div>
              <span>What to test next</span>
              {(briefing.executiveBriefing.whatToTest || []).map((item, index) => (
                <p key={`test-${index}`}><strong>{item.campaignName || "Account"}</strong>{item.text ? ` — ${item.text}` : ""}</p>
              ))}
            </div>
          </div>
        </section>
      )}

      {!!briefing?.crossPlatformInsights?.length && (
        <section className="ci-crossPlatform">
          <div className="ci-sectionHeading">
            <span>Cross-platform intelligence</span>
            <strong>What Google and Meta indicate together</strong>
          </div>
          <div className="ci-crossPlatformList">
            {briefing.crossPlatformInsights.map((item, index) => (
              <article key={`cross-${index}`} className={item.status || "learning"}>
                <span>{titleCase(item.category)}</span>
                <strong>{item.title}</strong>
                <p>{item.summary}</p>
                <small>{titleCase(item.confidence || "low")} confidence</small>
              </article>
            ))}
          </div>
        </section>
      )}

      {!!briefing?.campaignMemory?.length && (
        <section className="ci-memory">
          <div className="ci-sectionHeading">
            <span>Campaign memory</span>
            <strong>How campaign status changed since the previous briefing</strong>
          </div>
          {briefing.campaignMemory.map((item, index) => (
            <div key={`memory-${index}`}>
              <span>{item.platformLabel}</span>
              <strong>{item.campaignName}</strong>
              <p>{item.message}</p>
            </div>
          ))}
        </section>
      )}

      {briefing?.performanceIntelligence && (
        <section className="ci-piConnection">
          <div className="ci-sectionHeading">
            <span>Performance Intelligence connection</span>
            <strong>Creative traits ADGen can use when a finding is creative-related</strong>
          </div>
          {briefing.performanceIntelligence.available ? (
            <>
              <div className="ci-piTraits">
                {(briefing.performanceIntelligence.traits || []).map((trait) => (
                  <div key={`${trait.label}-${trait.value}`}>
                    <small>{trait.label}</small>
                    <strong>{trait.value}</strong>
                  </div>
                ))}
              </div>
              <p>{briefing.performanceIntelligence.recommendation}</p>
              <small>
                {briefing.performanceIntelligence.qualifiedCount || 0} qualified results · {briefing.performanceIntelligence.positiveCount || 0} positive results
              </small>
            </>
          ) : (
            <p>{briefing.performanceIntelligence.recommendation}</p>
          )}
        </section>
      )}

        </div>
      </details>

      <button type="button" className="ci-historyToggle" aria-expanded={timelineOpen} onClick={() => setTimelineOpen((value) => !value)}>
        <span><strong>Analysis history</strong><small>Review previous campaign briefings</small></span>
        <span>{timelineOpen ? "Hide −" : "Open +"}</span>
      </button>
      {timelineOpen && (
        <div className="ci-timelinePanel">
          <div className="ci-timelineHeader">
            <div>
              <span>Campaign Intelligence history</span>
              <strong>How your briefings have changed</strong>
            </div>
            <div className="ci-timelineFilters">
              {["all", "performance", "creative", "tracking", "google_ads", "meta_ads"].map((filter) => (
                <button
                  key={filter}
                  type="button"
                  className={timelineFilter === filter ? "active" : ""}
                  onClick={() => setTimelineFilter(filter)}
                >
                  {filter === "google_ads" ? "Google" : filter === "meta_ads" ? "Meta" : titleCase(filter)}
                </button>
              ))}
            </div>
          </div>

          {!filteredHistory.length ? (
            <div className="ci-timelineEmpty">No saved briefings match this filter yet.</div>
          ) : (
            <div className="ci-timeline">
              {filteredHistory.map((item) => {
                const first = item.findings?.[0];
                return (
                  <article key={item.historyId || `${item.generatedAt}-${item.dateRange}`}>
                    <div className="ci-timelineDot" />
                    <div>
                      <small>{timeLabel(item.generatedAt)} · {dateRangeLabel(item.dateRange)}</small>
                      <strong>{first?.title || item.headline}</strong>
                      <p>{first?.summary || item.summary}</p>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      )}

      {!findings.length ? (
        briefing?.healthyAnalysis && Object.keys(briefing.healthyAnalysis).length ? (
          <details className="ci-additionalIntelligence ci-healthyDisclosure">
            <summary><div><span>Stable campaign performance</span><strong>Review supporting evidence and healthy campaign signals</strong></div><small>Open review</small></summary>
          <div className="ci-healthyBriefing">
            <div className="ci-healthyIntro">
              <div>
                <span>What this means</span>
                <h4>No material campaign declines were detected</h4>
                <p>{briefing.healthyAnalysis.whatThisMeans}</p>
              </div>
              <span className={`ci-healthyConfidence ${briefing.healthyAnalysis.confidence || "low"}`}>
                {titleCase(briefing.healthyAnalysis.confidence || "low")} confidence
              </span>
            </div>

            {!!briefing.healthyAnalysis.evidence?.length && (
              <div className="ci-healthyEvidence">
                {briefing.healthyAnalysis.evidence.map((item) => (
                  <div key={`healthy-${item.label}`}>
                    <small>{item.label}</small>
                    <strong>{item.value}</strong>
                  </div>
                ))}
              </div>
            )}

            <div className="ci-healthyGrid">
              <div className="ci-healthySection working">
                <span>What is working well</span>
                <ul>
                  {(briefing.healthyAnalysis.workingWell || []).map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>

              <div className="ci-healthySection opportunities">
                <span>Things worth testing</span>
                <ul>
                  {(briefing.healthyAnalysis.opportunities || []).map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>
            </div>

            {briefing.healthyAnalysis.strongestCampaign?.campaignName && (
              <div className="ci-strongestCampaign">
                <div>
                  <span>Strongest current campaign signal</span>
                  <strong>{briefing.healthyAnalysis.strongestCampaign.campaignName}</strong>
                  <p>
                    {briefing.healthyAnalysis.strongestCampaign.platformLabel} · {briefing.healthyAnalysis.strongestCampaign.summary}
                  </p>
                </div>
              </div>
            )}

            <div className="ci-analystRecommendation">
              <span>ADGen recommendation</span>
              <p>{briefing.healthyAnalysis.recommendation}</p>
            </div>

            {!!briefing.healthyAnalysis.actions?.length && (
              <div className="ci-actions ci-healthyActions">
                {briefing.healthyAnalysis.actions.map((action) => (
                  <a
                    key={`healthy-${action.label}`}
                    href={action.href}
                    className={action.kind || "secondary"}
                  >
                    {action.label}
                  </a>
                ))}
              </div>
            )}

            {!!briefing?.dataNotes?.length && (
              <div className="ci-notes ci-healthyNotes">
                {briefing.dataNotes.map((note) => <span key={note}>{note}</span>)}
              </div>
            )}
          </div>
          </details>
        ) : (
          <div className="ci-empty">
            <h4>Campaign Intelligence is still learning</h4>
            <p>
              Refresh Google Ads or Meta Ads so ADGen has saved daily campaign history to review.
            </p>
            {!!briefing?.dataNotes?.length && (
              <div className="ci-notes">
                {briefing.dataNotes.map((note) => <span key={note}>{note}</span>)}
              </div>
            )}
          </div>
        )
      ) : null}

      {!!findings.length && !!briefing?.dataNotes?.length && <details className="ci-additionalIntelligence ci-dataNotesDisclosure">
        <summary><div><span>Data notes</span><strong>Coverage and limitations</strong></div><small>Open notes</small></summary>
        <div className="ci-notes ci-dataNotes">{briefing.dataNotes.map((note, index) => <span key={`note-${index}`}>{note}</span>)}</div>
      </details>}
      <p className="ci-readOnlyFooter">Read-only analysis. ADGen never changes budgets, bids, targeting, keywords, campaign status, or settings.</p>

      {expandedId && createPortal((() => {
        const selectedFinding = findings.find((finding) => finding.id === expandedId);
        if (!selectedFinding) return null;

        return (
          <div
            className="ci-findingDrawerBackdrop"
            role="presentation"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget) {
                setExpandedId(null);
              }
            }}
          >
            <aside
              ref={(node) => {
                findingDrawerRef.current = node;
                if (node) {
                  node.scrollTop = 0;
                }
              }}
              className="ci-findingDrawer"
              role="dialog"
              aria-modal="true"
              aria-labelledby={`ci-finding-title-${selectedFinding.id}`}
            >
              <div className="ci-findingDrawerHeader">
                <div>
                  <span>{titleCase(selectedFinding.category)}</span>
                  <small>
                    {selectedFinding.platformLabel} · {selectedFinding.campaignName}
                  </small>
                  <h4 id={`ci-finding-title-${selectedFinding.id}`}>
                    {selectedFinding.title}
                  </h4>
                  <p>{selectedFinding.summary}</p>
                </div>
                <button
                  type="button"
                  className="ci-findingDrawerClose"
                  onClick={() => setExpandedId(null)}
                  aria-label="Close detailed finding"
                >
                  ×
                </button>
              </div>

              <div className="ci-findingQuickSummary">
                <div>
                  <small>Detected</small>
                  <strong>{selectedFinding.summary}</strong>
                </div>

                <div className={`ci-primaryRecommendation ${selectedFinding.actionLevel || "review"}`}>
                  <small>{actionLevelLabel(selectedFinding.actionLevel)}</small>
                  <strong>
                    {selectedFinding.recommendedAction ||
                      "Review the campaign context before making a change."}
                  </strong>
                </div>

                <div>
                  <small>What to watch next</small>
                  <strong>
                    {selectedFinding.watchNext ||
                      "Monitor the affected KPI together with conversions and spend after any change."}
                  </strong>
                </div>
              </div>

              {selectedFinding.whyThisAction && (
                <div className="ci-findingWhyAction">
                  <span>Why ADGen recommends this</span>
                  <p>{selectedFinding.whyThisAction}</p>
                </div>
              )}

              <div className="ci-findingDrawerMeta">
                <span className={`ci-confidence ${selectedFinding.confidence}`}>
                  {titleCase(selectedFinding.confidence)} confidence
                </span>
              </div>

              <div className="ci-confidenceNote">
                Confidence is based on available impressions, clicks, spend, and conversion volume. Low-volume signals are intentionally treated cautiously.
              </div>

              <div className="ci-explanationGrid">
                <div><span>Why it matters</span><p>{selectedFinding.whyItMatters}</p></div>
                <div><span>How to interpret it</span><p>{selectedFinding.interpretation}</p></div>
              </div>

              {!!selectedFinding.evidence?.length && (
                <div className="ci-evidence">
                  {selectedFinding.evidence.map((item) => (
                    <div key={`${selectedFinding.id}-${item.label}`}>
                      <small>{item.label}</small>
                      <strong>{item.value}</strong>
                    </div>
                  ))}
                </div>
              )}

              {!!selectedFinding.reviewItems?.length && (
                <div className="ci-review">
                  <span>Supporting checklist</span>
                  <ul>
                    {selectedFinding.reviewItems.map((item) => (
                      <li key={`${selectedFinding.id}-${item}`}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              {!!selectedFinding.actions?.length && (
                <div className="ci-actions">
                  {selectedFinding.actions.map((action) => (
                    <a key={`${selectedFinding.id}-${action.label}`} href={action.href} className={action.kind || "secondary"}>
                      {action.label}
                    </a>
                  ))}
                </div>
              )}

              {findings.length > 1 && (
                <div className="ci-findingDrawerNav">
                  <span>Other findings</span>
                  <div>
                    {findings.map((finding) => (
                      <button
                        key={`drawer-${finding.id}`}
                        type="button"
                        className={finding.id === selectedFinding.id ? "active" : ""}
                        onClick={() => setExpandedId(finding.id)}
                      >
                        {finding.title}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </aside>
          </div>
        );
      })(), document.body)}

    </section>
  );
}
