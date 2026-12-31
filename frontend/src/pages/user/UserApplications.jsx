import React, { useState, useEffect, useCallback, useRef } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Header, Footer } from "../../components/user/site-chrome";
import { CompanyLogo } from "../../components/user/company-logo";
import { seekerAPI, API_HOST } from "../../lib/api";
import LoadingSkeleton from "../../components/LoadingSkeleton";
import {
  Calendar,
  ChevronDown,
  ChevronUp,
  Clock,
  CheckCircle2,
  XCircle,
  Lock,
  AlertCircle,
  FileText,
  UserCheck,
  Sparkles,
  History,
  RefreshCw,
  ArrowRight,
  Loader2,
  ShieldCheck,
} from "lucide-react";
import toast from "react-hot-toast";

const CANDIDATE_STATUS_LABELS = {
  withdrawn: "Withdrawn",
  offer: "Offer",
  rejected: "Rejected",
  on_hold: "On Hold",
  final_decision: "Final Decision",
  interview_stage: "Interview Stage",
  assessment_in_progress: "Assessment In Progress",
  assessment_invited: "Assessment Invited",
  result_released: "Result Released",
  pending_recruiter_review: "Pending Recruiter Review",
  pending_evaluation: "Pending Evaluation",
  assessment_submitted: "Assessment Submitted",
  under_initial_review: "Under Initial Review",
  application_submitted: "Application Submitted",
};

const CANDIDATE_STATUS_STYLES = {
  offer: "bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800",
  result_released: "bg-teal-50 dark:bg-teal-950/40 text-teal-700 dark:text-teal-300 border border-teal-200 dark:border-teal-800",
  assessment_invited: "bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300 border border-blue-200 dark:border-blue-800",
  assessment_in_progress: "bg-indigo-50 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800",
  interview_stage: "bg-violet-50 dark:bg-violet-950/40 text-violet-700 dark:text-violet-300 border border-violet-200 dark:border-violet-800",
  final_decision: "bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800",
  pending_recruiter_review: "bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800",
  pending_evaluation: "bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800",
  assessment_submitted: "bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800",
  under_initial_review: "bg-muted text-foreground border border-border",
  application_submitted: "bg-muted text-muted-foreground border border-border",
  on_hold: "bg-orange-50 dark:bg-orange-950/40 text-orange-700 dark:text-orange-300 border border-orange-200 dark:border-orange-800",
  rejected: "bg-destructive/10 text-destructive border border-destructive/20",
  withdrawn: "bg-zinc-100 dark:bg-zinc-900 text-zinc-600 dark:text-zinc-400 border border-zinc-200 dark:border-zinc-800",
};

const INVITATION_STATUS_META = {
  invited: {
    label: "Invited",
    className: "bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300 border border-blue-200 dark:border-blue-800",
  },
  in_progress: {
    label: "In Progress",
    className: "bg-indigo-50 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800",
  },
  submitted: {
    label: "Submitted",
    className: "bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800",
  },
  expired: {
    label: "Expired",
    className: "bg-orange-50 dark:bg-orange-950/40 text-orange-700 dark:text-orange-300 border border-orange-200 dark:border-orange-800",
  },
  revoked: {
    label: "Revoked",
    className: "bg-destructive/10 text-destructive border border-destructive/20",
  },
};

const ATTEMPTED_STATUSES = new Set(["submitted", "completed", "evaluated"]);
const TERMINAL_OR_PAUSED_STATUSES = new Set(["rejected", "withdrawn", "offer", "on_hold"]);
const IN_REVIEW_STATUSES = new Set([
  "application_submitted",
  "under_initial_review",
  "assessment_submitted",
  "pending_evaluation",
  "pending_recruiter_review",
  "result_released",
  "interview_stage",
  "final_decision",
  "on_hold",
]);

function getCandidateStatusKey(app) {
  return String(app?.candidate_status || "").toLowerCase();
}

function getStatusBadgeMeta(app) {
  const cs = getCandidateStatusKey(app);
  if (cs) {
    return {
      label: app.candidate_status_label || CANDIDATE_STATUS_LABELS[cs] || cs.replace(/_/g, " "),
      className: CANDIDATE_STATUS_STYLES[cs] || "bg-muted text-muted-foreground border border-border",
    };
  }
  const legacy = String(app?.status || "").toLowerCase();
  if (legacy === "hired") {
    return { label: "Offer Made", className: CANDIDATE_STATUS_STYLES.offer };
  }
  if (legacy === "rejected") {
    return { label: "Rejected", className: CANDIDATE_STATUS_STYLES.rejected };
  }
  if (legacy === "shortlisted") {
    return { label: "Shortlisted", className: CANDIDATE_STATUS_STYLES.assessment_invited };
  }
  return { label: "Applied", className: CANDIDATE_STATUS_STYLES.application_submitted };
}

function matchesFilter(app, filterId) {
  const cs = getCandidateStatusKey(app);
  if (filterId === "all") return true;
  if (filterId === "action_required") {
    return (
      cs === "assessment_invited" ||
      cs === "assessment_in_progress" ||
      (cs === "offer" && !app?.accepted_terms)
    );
  }
  if (filterId === "in_review") {
    if (cs) return IN_REVIEW_STATUSES.has(cs);
    return app?.status === "applied" || app?.status === "shortlisted";
  }
  if (filterId === "offers") {
    return cs === "offer" || app?.status === "hired";
  }
  if (filterId === "closed") {
    return cs === "rejected" || cs === "withdrawn" || (!cs && app?.status === "rejected");
  }
  return true;
}

function isRoundAttempted(round) {
  if (!round) return false;
  const status = String(round.attempt_status || "").toLowerCase();
  return (
    ATTEMPTED_STATUSES.has(status) ||
    (round.score !== undefined && round.score !== null)
  );
}

function getEvaluationBadge(round) {
  if (!round) return null;
  if (round.result_released === true) {
    return {
      label: "Result Released",
      className: "bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800",
    };
  }
  const attStatus = String(round.attempt_status || "").toLowerCase();
  if (attStatus === "evaluated") {
    return {
      label: "Pending Human Review",
      className: "bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800",
    };
  }
  if (
    attStatus === "submitted" ||
    attStatus === "completed" ||
    round.release_state === "pending_evaluation"
  ) {
    return {
      label: "Pending Evaluation",
      className: "bg-sky-50 dark:bg-sky-950/40 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800",
    };
  }
  if (round.release_state === "pending_review") {
    return {
      label: "Pending Human Review",
      className: "bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-800",
    };
  }
  return null;
}

function sanitizeLaunchUrl(data) {
  let target = "";
  if (data?.launch_url && typeof data.launch_url === "string") {
    const raw = data.launch_url.trim();
    if (raw.startsWith("/test/")) {
      target = raw;
    }
  }
  if (!target && data?.token && typeof data.token === "string") {
    target = `/test/entry?token=${encodeURIComponent(data.token)}`;
  }
  if (!target) return null;
  try {
    const parsed = new URL(target, "https://between.local");
    parsed.searchParams.delete("is_mock_test");
    return `${parsed.pathname}${parsed.search}`;
  } catch {
    return null;
  }
}

function getSafeOfferLetterUrl(rawPath) {
  if (typeof rawPath !== "string") return null;
  if (!rawPath.startsWith("/") || rawPath.startsWith("//")) return null;
  return `${API_HOST}${rawPath}`;
}

function formatDate(dateStr) {
  if (!dateStr) return "";
  const d = new Date(dateStr);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function formatDateTime(dateStr) {
  if (!dateStr) return "";
  const d = new Date(dateStr);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatEventLabel(raw) {
  if (!raw || typeof raw !== "string") return "Status Update";
  return raw
    .replace(/_/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function normalizeTimelineEvents(response) {
  const list = Array.isArray(response)
    ? response
    : Array.isArray(response?.items)
      ? response.items
      : Array.isArray(response?.events)
        ? response.events
        : Array.isArray(response?.timeline)
          ? response.timeline
          : [];
  return [...list].sort((a, b) => {
    const ta = new Date(a?.created_at || a?.timestamp || a?.occurred_at || a?.at || 0).getTime();
    const tb = new Date(b?.created_at || b?.timestamp || b?.occurred_at || b?.at || 0).getTime();
    if (Number.isNaN(ta) || Number.isNaN(tb)) return 0;
    return ta - tb;
  });
}

function isNotFoundError(err) {
  if (!err) return false;
  if (err.status === 404) return true;
  const msg = String(err.message || "").toLowerCase();
  return msg.includes("404") || msg.includes("not found");
}

function CountdownTimer({ targetDate, serverTime, onComplete }) {
  const [timeLeft, setTimeLeft] = useState(0);
  const onCompleteRef = useRef(onComplete);
  onCompleteRef.current = onComplete;

  useEffect(() => {
    if (!targetDate) return;
    const targetUtc = new Date(targetDate).getTime();
    const serverUtc = new Date(serverTime).getTime();
    if (Number.isNaN(targetUtc) || Number.isNaN(serverUtc)) return;
    const initialDiff = targetUtc - serverUtc;
    const startTime = Date.now();
    let fired = false;

    const updateTimer = () => {
      const elapsed = Date.now() - startTime;
      const remaining = initialDiff - elapsed;
      if (remaining <= 0) {
        setTimeLeft(0);
        if (!fired) {
          fired = true;
          if (onCompleteRef.current) onCompleteRef.current();
        }
      } else {
        setTimeLeft(remaining);
      }
    };

    updateTimer();
    const interval = setInterval(updateTimer, 1000);
    return () => clearInterval(interval);
  }, [targetDate, serverTime]);

  if (timeLeft <= 0) {
    return (
      <span className="text-xs font-medium text-amber-600 dark:text-amber-400 flex items-center gap-1">
        <Clock className="h-3.5 w-3.5" />
        Awaiting update
      </span>
    );
  }

  const seconds = Math.floor((timeLeft / 1000) % 60);
  const minutes = Math.floor((timeLeft / 1000 / 60) % 60);
  const hours = Math.floor((timeLeft / (1000 * 60 * 60)) % 24);
  const days = Math.floor(timeLeft / (1000 * 60 * 60 * 24));

  return (
    <span className="font-mono text-xs bg-primary/10 text-primary px-2.5 py-1 rounded-full flex items-center gap-1.5 font-semibold">
      <Clock className="h-3.5 w-3.5" />
      {days > 0 ? `${days}d ` : ""}
      {hours.toString().padStart(2, "0")}:{minutes.toString().padStart(2, "0")}:{seconds.toString().padStart(2, "0")}
    </span>
  );
}

const FILTER_TABS = [
  { id: "all", label: "All" },
  { id: "action_required", label: "Action Required" },
  { id: "in_review", label: "In Review" },
  { id: "offers", label: "Offers" },
  { id: "closed", label: "Closed" },
];

export default function UserApplications() {
  const location = useLocation();
  const navigate = useNavigate();
  const [applications, setApplications] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("all");
  const [expandedAppId, setExpandedAppId] = useState(null);
  const [serverTime, setServerTime] = useState(new Date().toISOString());
  const [launchingKey, setLaunchingKey] = useState(null);
  const [detailByAppId, setDetailByAppId] = useState({});
  const [timelineByAppId, setTimelineByAppId] = useState({});
  const fetchedAppsRef = useRef(new Set());
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const fetchApplications = useCallback(() => {
    setLoading(true);
    setError("");
    seekerAPI
      .getApplications()
      .then((data) => {
        if (!mountedRef.current) return;
        setApplications(Array.isArray(data?.applications) ? data.applications : []);
        setServerTime(data?.server_time || new Date().toISOString());
      })
      .catch((err) => {
        if (!mountedRef.current) return;
        console.error(err);
        const msg = err?.message || "Failed to load applications";
        setError(msg);
        toast.error(msg);
      })
      .finally(() => {
        if (mountedRef.current) setLoading(false);
      });
  }, []);

  useEffect(() => {
    fetchApplications();
  }, [fetchApplications]);

  const loadExpandedApp = useCallback((appId, force = false) => {
    if (!appId) return;
    if (!force && fetchedAppsRef.current.has(appId)) return;
    fetchedAppsRef.current.add(appId);

    setDetailByAppId((prev) => ({
      ...prev,
      [appId]: { loading: true, data: prev[appId]?.data || null, error: null },
    }));
    setTimelineByAppId((prev) => ({
      ...prev,
      [appId]: { loading: true, events: prev[appId]?.events || [], error: null, unavailable: false },
    }));

    if (typeof seekerAPI.getApplication === "function") {
      seekerAPI
        .getApplication(appId)
        .then((data) => {
          if (!mountedRef.current) return;
          setDetailByAppId((prev) => ({
            ...prev,
            [appId]: { loading: false, data: data || null, error: null },
          }));
        })
        .catch((err) => {
          if (!mountedRef.current) return;
          setDetailByAppId((prev) => ({
            ...prev,
            [appId]: {
              loading: false,
              data: prev[appId]?.data || null,
              error: isNotFoundError(err) ? null : (err?.message || "Could not refresh application details."),
            },
          }));
        });
    } else {
      setDetailByAppId((prev) => ({
        ...prev,
        [appId]: { loading: false, data: prev[appId]?.data || null, error: null },
      }));
    }

    if (typeof seekerAPI.getTimeline === "function") {
      seekerAPI
        .getTimeline(appId)
        .then((data) => {
          if (!mountedRef.current) return;
          setTimelineByAppId((prev) => ({
            ...prev,
            [appId]: {
              loading: false,
              events: normalizeTimelineEvents(data),
              error: null,
              unavailable: false,
            },
          }));
        })
        .catch((err) => {
          if (!mountedRef.current) return;
          setTimelineByAppId((prev) => ({
            ...prev,
            [appId]: {
              loading: false,
              events: [],
              error: isNotFoundError(err) ? null : "Timeline is temporarily unavailable.",
              unavailable: true,
            },
          }));
        });
    } else {
      setTimelineByAppId((prev) => ({
        ...prev,
        [appId]: { loading: false, events: [], error: null, unavailable: true },
      }));
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const appIdParam = params.get("app_id");
    if (appIdParam && applications.some((app) => String(app.id) === String(appIdParam))) {
      setFilter("all");
      setExpandedAppId(appIdParam);
      const timer = setTimeout(() => {
        const el = document.getElementById(`app-card-${appIdParam}`);
        if (el && typeof el.scrollIntoView === "function") {
          el.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }, 300);
      return () => clearTimeout(timer);
    }
    return undefined;
  }, [location.search, applications]);

  useEffect(() => {
    if (expandedAppId) {
      loadExpandedApp(expandedAppId);
    }
  }, [expandedAppId, loadExpandedApp]);

  const toggleExpand = (id) => {
    setExpandedAppId((prev) => (prev === id ? null : id));
  };

  const handleLaunchAssessment = async (e, appId, roundId) => {
    e.stopPropagation();
    const key = `${appId}:${roundId}`;
    if (launchingKey) return;
    setLaunchingKey(key);
    try {
      const data = await seekerAPI.launchAssessment(appId, roundId);
      const targetUrl = sanitizeLaunchUrl(data);
      if (!targetUrl) {
        toast.error("Assessment link could not be prepared. Please refresh and try again.");
        return;
      }
      navigate(targetUrl);
    } catch (err) {
      toast.error(err?.message || "Failed to start assessment. Please try again.");
    } finally {
      if (mountedRef.current) setLaunchingKey(null);
    }
  };

  const filteredApps = applications.filter((app) => matchesFilter(app, filter));

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <Header />

      <section className="mx-auto max-w-7xl w-full px-4 sm:px-6 pt-10">
        <div className="max-w-2xl">
          <div className="text-xs font-medium uppercase tracking-wider text-primary">Dashboard</div>
          <h1 className="mt-2 font-display text-4xl font-semibold tracking-tight sm:text-5xl">Your Job Applications</h1>
          <p className="mt-3 text-muted-foreground">Track the status of your live submissions, assessments, and hiring updates.</p>
        </div>

        {/* Tab Filters */}
        <div className="flex border-b border-border mt-8 gap-5 sm:gap-6 text-sm overflow-x-auto hide-scrollbar">
          {FILTER_TABS.map((tab) => {
            const count = applications.filter((app) => matchesFilter(app, tab.id)).length;
            const isActive = filter === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setFilter(tab.id);
                  setExpandedAppId(null);
                }}
                className={`pb-3 font-medium transition relative whitespace-nowrap inline-flex items-center gap-1.5 shrink-0 ${
                  isActive
                    ? "text-primary border-b-2 border-primary"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <span>{tab.label}</span>
                {!loading && !error && (
                  <span
                    className={`text-[11px] font-semibold px-1.5 py-0.5 rounded-full ${
                      isActive ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground"
                    }`}
                  >
                    {count}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </section>

      <section className="mx-auto max-w-7xl w-full flex-1 px-4 sm:px-6 py-10">
        {loading ? (
          <div className="space-y-4">
            {[1, 2, 3].map((i) => (
              <div key={i} className="rounded-3xl border border-border bg-card p-6 flex items-center justify-between gap-4">
                <div className="flex items-center gap-4 flex-1">
                  <LoadingSkeleton width="48px" height="48px" borderRadius="10px" />
                  <div className="space-y-2 flex-1 max-w-sm">
                    <LoadingSkeleton width="180px" height="18px" />
                    <div className="flex gap-2">
                      <LoadingSkeleton width="100px" height="12px" />
                      <LoadingSkeleton width="80px" height="12px" />
                    </div>
                  </div>
                </div>
                <LoadingSkeleton width="100px" height="28px" className="pill" />
              </div>
            ))}
          </div>
        ) : error ? (
          <div
            role="alert"
            className="rounded-3xl border border-destructive/30 bg-destructive/5 p-8 sm:p-10 text-center max-w-xl mx-auto"
          >
            <div className="mx-auto grid h-12 w-12 place-items-center rounded-2xl bg-destructive/10 text-destructive mb-4">
              <AlertCircle className="h-6 w-6" />
            </div>
            <h2 className="font-display text-lg font-semibold text-foreground">Unable to load applications</h2>
            <p className="mt-2 text-sm text-muted-foreground">{error}</p>
            <button
              type="button"
              onClick={fetchApplications}
              className="mt-5 pill bg-primary text-primary-foreground px-5 py-2.5 text-xs font-semibold inline-flex items-center gap-1.5 hover:bg-primary/90 transition"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Retry
            </button>
          </div>
        ) : applications.length === 0 ? (
          <div className="text-center p-10 sm:p-12 border border-dashed border-border rounded-3xl bg-card">
            <h2 className="font-display text-lg font-semibold text-foreground">No applications yet</h2>
            <p className="mt-2 text-sm text-muted-foreground max-w-md mx-auto">
              Once you apply to roles on Between, you&apos;ll be able to track assessments, review updates, and manage offers here.
            </p>
            <Link
              to="/jobs/search"
              className="mt-5 pill bg-primary text-primary-foreground px-6 py-2.5 text-sm font-semibold inline-flex items-center gap-1.5 hover:bg-primary/90 transition"
            >
              Browse Jobs <ArrowRight className="h-4 w-4" />
            </Link>
          </div>
        ) : filteredApps.length === 0 ? (
          <div className="text-center p-10 sm:p-12 border border-dashed border-border rounded-3xl bg-card text-muted-foreground">
            <p className="text-sm">No applications found matching this category.</p>
            <button
              type="button"
              onClick={() => setFilter("all")}
              className="mt-4 pill border border-border bg-background px-4 py-2 text-xs font-semibold text-foreground hover:bg-muted transition"
            >
              Show All Applications
            </button>
          </div>
        ) : (
          <div className="space-y-4">
            {filteredApps.map((app) => {
              const isExpanded = expandedAppId === app.id;
              const detailState = detailByAppId[app.id];
              const timelineState = timelineByAppId[app.id];
              const displayApp = detailState?.data ? { ...app, ...detailState.data } : app;
              const candidateStatus = getCandidateStatusKey(displayApp);
              const badgeMeta = getStatusBadgeMeta(displayApp);
              const isTerminalOrPaused =
                TERMINAL_OR_PAUSED_STATUSES.has(candidateStatus) ||
                displayApp.status === "rejected" ||
                displayApp.status === "hired";
              const isOffer = candidateStatus === "offer" || displayApp.status === "hired";

              const rounds = Array.isArray(displayApp.rounds) ? displayApp.rounds : [];
              const sortedRounds = [...rounds].sort((a, b) => Number(a.order) - Number(b.order));

              const activeRoundObj =
                sortedRounds.find((r) => Number(r.order) === Number(displayApp.visible_round_index)) ||
                sortedRounds[0];
              const matchingLaunchRound = displayApp.launchable_round_id
                ? sortedRounds.find((r) => r.round_id && String(r.round_id) === String(displayApp.launchable_round_id))
                : null;
              const targetRoundObj = matchingLaunchRound || activeRoundObj;
              const activeHasDate = Boolean(activeRoundObj?.result_announcement_date);
              const activeDatePassed =
                activeHasDate && new Date(serverTime) >= new Date(activeRoundObj.result_announcement_date);
              const activeIsScheduled = activeHasDate && !activeDatePassed;
              const activeIsAttempted = isRoundAttempted(targetRoundObj);

              const canLaunchAssessment = Boolean(
                displayApp.can_launch_round &&
                displayApp.launchable_round_id &&
                !isTerminalOrPaused &&
                !activeIsAttempted
              );
              const isLaunchingThis = launchingKey === `${displayApp.id}:${displayApp.launchable_round_id}`;
              const safeOfferUrl = getSafeOfferLetterUrl(displayApp.offer_letter_url);
              const events = timelineState?.events || [];

              return (
                <div
                  key={app.id}
                  id={`app-card-${app.id}`}
                  className={`rounded-3xl border border-border bg-card transition duration-200 overflow-hidden ${
                    isExpanded ? "google-shadow border-primary/20" : "hover:border-primary/20"
                  }`}
                >
                  {/* Card Header */}
                  <div
                    onClick={() => toggleExpand(app.id)}
                    className="flex flex-col sm:flex-row sm:items-center justify-between p-5 sm:p-6 gap-4 cursor-pointer hover:bg-muted/10 transition"
                  >
                    <div className="flex items-start sm:items-center gap-4 min-w-0">
                      <CompanyLogo name={displayApp.company_name} logoPath={displayApp.company_logo_path} color="#2563eb" size={52} />
                      <div className="min-w-0">
                        <h3 className="font-display text-lg font-semibold tracking-tight truncate">{displayApp.job_title}</h3>
                        <p className="text-sm text-muted-foreground font-medium truncate">{displayApp.company_name}</p>
                        <p className="text-xs text-muted-foreground/80 mt-1 flex items-center gap-1.5">
                          <Calendar className="h-3.5 w-3.5 shrink-0" />
                          Applied on {formatDate(displayApp.applied_at) || "Recently"}
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center justify-between sm:justify-end gap-3 w-full sm:w-auto">
                      <div className="flex flex-col items-start sm:items-end gap-1.5">
                        <span className={`pill font-semibold text-xs px-3 py-1 ${badgeMeta.className}`}>
                          {badgeMeta.label}
                        </span>

                        {canLaunchAssessment ? (
                          <button
                            type="button"
                            disabled={Boolean(launchingKey)}
                            onClick={(e) => handleLaunchAssessment(e, displayApp.id, displayApp.launchable_round_id)}
                            className="mt-1 text-xs font-bold px-3.5 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-700 disabled:opacity-60 text-white shadow-sm transition inline-flex items-center gap-1.5 cursor-pointer"
                          >
                            {isLaunchingThis ? (
                              <>
                                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Starting...
                              </>
                            ) : (
                              <>Start Assessment →</>
                            )}
                          </button>
                        ) : activeIsScheduled && !isTerminalOrPaused ? (
                          <div
                            className="flex items-center gap-1.5 mt-1 text-xs text-muted-foreground font-medium bg-muted/50 px-2.5 py-1 rounded-lg border border-border"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <span>Result release in:</span>
                            <CountdownTimer
                              targetDate={activeRoundObj.result_announcement_date}
                              serverTime={serverTime}
                              onComplete={fetchApplications}
                            />
                          </div>
                        ) : null}
                      </div>

                      <div className="p-1.5 rounded-full hover:bg-muted text-muted-foreground shrink-0">
                        {isExpanded ? <ChevronUp className="h-5 w-5" /> : <ChevronDown className="h-5 w-5" />}
                      </div>
                    </div>
                  </div>

                  {/* Expanded Accordion Panel */}
                  {isExpanded && (
                    <div className="border-t border-border bg-muted/20 p-5 sm:p-6 space-y-8 animate-in slide-in-from-top-1 duration-200">
                      {detailState?.error && (
                        <div className="rounded-xl border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/30 px-3.5 py-2 text-xs text-amber-800 dark:text-amber-300 flex items-center gap-2">
                          <AlertCircle className="h-4 w-4 shrink-0" />
                          <span>Showing cached application details. {detailState.error}</span>
                        </div>
                      )}

                      {/* Offer Acceptance Banner */}
                      {isOffer && (
                        <div
                          className={`rounded-2xl border p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 transition-all ${
                            displayApp.accepted_terms
                              ? "bg-emerald-50 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-800 text-emerald-800 dark:text-emerald-200"
                              : "bg-blue-50 dark:bg-blue-950/30 border-blue-200 dark:border-blue-800 text-blue-800 dark:text-blue-200"
                          }`}
                        >
                          <div className="flex items-start gap-3">
                            <CheckCircle2
                              className={`h-6 w-6 shrink-0 mt-0.5 ${
                                displayApp.accepted_terms ? "text-emerald-600" : "text-blue-600"
                              }`}
                            />
                            <div>
                              <h5 className="font-bold text-sm flex items-center gap-1.5">
                                {displayApp.accepted_terms ? (
                                  <>
                                    Offer Accepted! <Sparkles className="h-4 w-4 text-emerald-600 inline" />
                                  </>
                                ) : (
                                  <>
                                    Congratulations! You have an Offer! <Sparkles className="h-4 w-4 text-blue-600 inline" />
                                  </>
                                )}
                              </h5>
                              <p className="text-xs mt-1 leading-normal opacity-90">
                                {displayApp.accepted_terms
                                  ? `You have accepted the offer from ${displayApp.company_name} and agreed to the salary & employment terms.`
                                  : `${displayApp.company_name} has extended an offer to you. Please accept the salary & employment terms to finalize your hiring.`}
                              </p>
                            </div>
                          </div>
                          <div className="flex items-center gap-3 shrink-0 self-start sm:self-center flex-wrap">
                            {safeOfferUrl && (
                              <a
                                href={safeOfferUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="pill bg-emerald-600 hover:bg-emerald-700 text-white px-5 py-2 text-xs font-bold transition shadow-sm flex items-center gap-1.5"
                              >
                                <FileText className="h-3.5 w-3.5" /> Download Offer Letter
                              </a>
                            )}
                            {!displayApp.accepted_terms && (
                              <button
                                type="button"
                                onClick={async () => {
                                  const toastId = toast.loading("Accepting offer and terms...");
                                  try {
                                    await seekerAPI.acceptOffer(displayApp.id);
                                    toast.success("Offer accepted successfully!", { id: toastId });
                                    fetchedAppsRef.current.delete(displayApp.id);
                                    fetchApplications();
                                    loadExpandedApp(displayApp.id, true);
                                  } catch (err) {
                                    toast.error(err?.message || "Failed to accept offer", { id: toastId });
                                  }
                                }}
                                className="pill bg-[#2563EB] hover:bg-[#1D4ED8] text-white px-5 py-2 text-xs font-bold shrink-0 transition shadow-sm"
                              >
                                Accept Offer {"&"} Terms
                              </button>
                            )}
                          </div>
                        </div>
                      )}

                      {/* Top Details */}
                      <div className="grid md:grid-cols-3 gap-6">
                        <div className="md:col-span-2">
                          <h4 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                            <FileText className="h-4 w-4" /> Cover Note
                          </h4>
                          <p className="text-sm text-foreground mt-2 italic leading-relaxed whitespace-pre-line bg-card border border-border/50 p-4 rounded-2xl break-words">
                            {displayApp.cover_note || "No cover note provided."}
                          </p>
                        </div>
                        <div>
                          <h4 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                            <ShieldCheck className="h-4 w-4" /> Current Status
                          </h4>
                          <div className="mt-2 text-xs bg-card border border-border/50 p-4 rounded-2xl space-y-2.5">
                            <div>
                              <span className={`pill font-semibold text-xs px-2.5 py-0.5 inline-flex ${badgeMeta.className}`}>
                                {badgeMeta.label}
                              </span>
                            </div>
                            {displayApp.applied_at && (
                              <div className="text-muted-foreground">
                                Submitted: <span className="font-medium text-foreground">{formatDate(displayApp.applied_at)}</span>
                              </div>
                            )}
                            {displayApp.updated_at && (
                              <div className="text-muted-foreground">
                                Last updated: <span className="font-medium text-foreground">{formatDate(displayApp.updated_at)}</span>
                              </div>
                            )}
                            {displayApp.rejection_reason && candidateStatus === "rejected" && (
                              <div className="pt-1 border-t border-border/60 text-muted-foreground whitespace-pre-wrap break-words">
                                {String(displayApp.rejection_reason)}
                              </div>
                            )}
                          </div>
                        </div>
                      </div>

                      {/* Assessments & Results */}
                      <div>
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-5">
                          <h4 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                            <UserCheck className="h-4 w-4" /> Assessments &amp; Results
                          </h4>
                          {detailState?.loading && (
                            <span className="text-[11px] text-muted-foreground inline-flex items-center gap-1">
                              <Loader2 className="h-3 w-3 animate-spin" /> Syncing details...
                            </span>
                          )}
                        </div>

                        {sortedRounds.length === 0 ? (
                          <div className="rounded-2xl border border-dashed border-border bg-card/60 px-4 py-5 text-xs text-muted-foreground">
                            No assessment rounds have been scheduled for this application yet.
                          </div>
                        ) : (
                          <>
                            <div className="relative pl-6 sm:pl-8 border-l border-border/80 ml-3 py-2 space-y-6">
                              {sortedRounds.map((round) => {
                                const isCompleted = Number(round.order) < Number(displayApp.visible_round_index);
                                const isActive = Number(round.order) === Number(displayApp.visible_round_index);
                                const hasDate = Boolean(round.result_announcement_date);
                                const datePassed =
                                  hasDate && new Date(serverTime) >= new Date(round.result_announcement_date);
                                const isScheduled = hasDate && !datePassed;
                                const invKey = String(round.invitation_status || "").toLowerCase();
                                const invMeta = INVITATION_STATUS_META[invKey] || null;
                                const evalBadge = getEvaluationBadge(round);
                                const roundIsAttempted = isRoundAttempted(round);
                                const isThisRoundLaunchable = Boolean(
                                  canLaunchAssessment &&
                                  ((round.round_id && String(round.round_id) === String(displayApp.launchable_round_id)) ||
                                    (!round.round_id && isActive)) &&
                                  !roundIsAttempted
                                );

                                let iconEl = <Lock className="h-4 w-4 text-muted-foreground/60" />;
                                if (isCompleted || round.result_released === true) {
                                  iconEl = <CheckCircle2 className="h-5 w-5 text-emerald-600" />;
                                } else if (isActive) {
                                  if (candidateStatus === "rejected" || displayApp.status === "rejected") {
                                    iconEl = <XCircle className="h-5 w-5 text-destructive" />;
                                  } else if (isOffer) {
                                    iconEl = <CheckCircle2 className="h-5 w-5 text-emerald-600" />;
                                  } else {
                                    iconEl = <CircleProgress />;
                                  }
                                }

                                const hasReleasedScore =
                                  round.result_released === true &&
                                  round.score !== null &&
                                  round.score !== undefined;
                                const hasReleasedFeedback =
                                  round.result_released === true && Boolean(round.feedback);

                                return (
                                  <div key={round.round_id || round.order} className="relative">
                                    <div className="absolute -left-[35px] sm:-left-[43px] top-0.5 flex h-7 w-7 items-center justify-center rounded-full bg-background border border-border">
                                      {iconEl}
                                    </div>

                                    <div className="rounded-2xl border border-border/70 bg-card p-4">
                                      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-2">
                                        <div className="min-w-0 flex-1">
                                          <div className="flex items-center gap-2 flex-wrap">
                                            <h5
                                              className={`font-display text-sm font-semibold tracking-tight ${
                                                isActive ? "text-foreground" : "text-muted-foreground"
                                              }`}
                                            >
                                              {round.name || `Round ${round.order}`}
                                            </h5>
                                            {isActive && !isTerminalOrPaused && (
                                              <span className="pill text-[10px] bg-primary/10 text-primary font-bold px-2 py-0.5">
                                                Active Round
                                              </span>
                                            )}
                                            {invMeta && (
                                              <span className={`pill text-[10px] font-semibold px-2 py-0.5 ${invMeta.className}`}>
                                                {invMeta.label}
                                              </span>
                                            )}
                                            {evalBadge && (
                                              <span className={`pill text-[10px] font-semibold px-2 py-0.5 ${evalBadge.className}`}>
                                                {evalBadge.label}
                                              </span>
                                            )}
                                          </div>

                                          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                                            {hasReleasedScore && (
                                              <span className="text-[11px] font-bold px-2.5 py-0.5 rounded-full bg-blue-50 dark:bg-blue-950/50 text-blue-700 dark:text-blue-300 border border-blue-200 dark:border-blue-800">
                                                Score: {round.score}%
                                              </span>
                                            )}
                                            {round.interviewer &&
                                              round.interviewer.trim() !== "" &&
                                              round.interviewer.trim().toLowerCase() !== "not assigned" && (
                                                <span>
                                                  Interviewer:{" "}
                                                  <span className="font-medium text-foreground/80">
                                                    {round.interviewer}
                                                  </span>
                                                </span>
                                              )}
                                            {round.result_released === true && round.released_at && (
                                              <span>Released {formatDate(round.released_at)}</span>
                                            )}
                                          </div>

                                          {hasReleasedFeedback && (
                                            <div className="mt-3 rounded-xl border border-border bg-muted/40 px-3.5 py-2.5 text-xs text-foreground whitespace-pre-wrap break-words">
                                              {String(round.feedback)}
                                            </div>
                                          )}

                                          {isThisRoundLaunchable && (
                                            <div className="mt-3">
                                              <button
                                                type="button"
                                                disabled={Boolean(launchingKey)}
                                                onClick={(e) =>
                                                  handleLaunchAssessment(e, displayApp.id, displayApp.launchable_round_id)
                                                }
                                                className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 disabled:opacity-60 text-white font-semibold px-4 py-1.5 text-xs transition shadow-sm cursor-pointer"
                                              >
                                                {isLaunchingThis ? (
                                                  <>
                                                    <Loader2 className="h-3.5 w-3.5 animate-spin" /> Starting...
                                                  </>
                                                ) : (
                                                  <>Start Assessment →</>
                                                )}
                                              </button>
                                            </div>
                                          )}
                                        </div>

                                        {isScheduled && isActive && !isTerminalOrPaused && (
                                          <div className="flex items-center gap-2 mt-1 sm:mt-0 self-start sm:self-center shrink-0">
                                            <span className="text-xs text-muted-foreground font-medium">Result release in:</span>
                                            <CountdownTimer
                                              targetDate={round.result_announcement_date}
                                              serverTime={serverTime}
                                              onComplete={fetchApplications}
                                            />
                                          </div>
                                        )}
                                      </div>
                                    </div>
                                  </div>
                                );
                              })}
                            </div>

                            <p className="mt-4 text-xs text-muted-foreground flex items-center gap-1.5">
                              <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-primary" />
                              <span>Assessment results are one part of a holistic human review.</span>
                            </p>
                          </>
                        )}
                      </div>

                      {/* Application Timeline */}
                      <div className="pt-2 border-t border-border/70">
                        <h4 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5 mb-4">
                          <History className="h-4 w-4" /> Application Timeline
                        </h4>

                        {timelineState?.loading ? (
                          <div className="space-y-3">
                            <LoadingSkeleton width="60%" height="14px" />
                            <LoadingSkeleton width="45%" height="14px" />
                          </div>
                        ) : events.length === 0 ? (
                          <div className="rounded-2xl border border-dashed border-border bg-card/60 px-4 py-4 text-xs text-muted-foreground">
                            {timelineState?.error || "No timeline updates yet."}
                          </div>
                        ) : (
                          <ol className="relative pl-5 border-l border-border space-y-4 ml-2">
                            {events.map((event, idx) => {
                              const title =
                                event?.title ||
                                event?.label ||
                                event?.event_label ||
                                event?.status_label ||
                                event?.to_stage_label ||
                                formatEventLabel(event?.event_type || event?.to_stage || event?.stage);
                              const description = event?.description || event?.message || event?.summary || "";
                              const ts =
                                event?.created_at || event?.timestamp || event?.occurred_at || event?.at;
                              return (
                                <li key={event?.id || `${idx}-${title}`} className="relative">
                                  <span className="absolute -left-[25px] top-1.5 h-2.5 w-2.5 rounded-full bg-primary ring-4 ring-background" />
                                  <div className="flex flex-col sm:flex-row sm:items-baseline sm:justify-between gap-1">
                                    <span className="text-xs font-semibold text-foreground">{String(title)}</span>
                                    {ts && formatDateTime(ts) && (
                                      <span className="text-[11px] text-muted-foreground shrink-0">
                                        {formatDateTime(ts)}
                                      </span>
                                    )}
                                  </div>
                                  {description && (
                                    <p className="mt-0.5 text-xs text-muted-foreground whitespace-pre-wrap break-words">
                                      {String(description)}
                                    </p>
                                  )}
                                </li>
                              );
                            })}
                          </ol>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <Footer />
    </div>
  );
}

function CircleProgress() {
  return (
    <span className="relative flex h-3 w-3">
      <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-primary opacity-75"></span>
      <span className="relative inline-flex rounded-full h-3 w-3 bg-primary"></span>
    </span>
  );
}
