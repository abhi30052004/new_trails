import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Camera,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Columns2,
  Database,
  Download,
  ExternalLink,
  Eye,
  FileCode2,
  Filter,
  Globe,
  Hash,
  Image as ImageIcon,
  Layers,
  Loader2,
  Maximize2,
  Play,
  RefreshCw,
  Search,
  Server,
  ShieldAlert,
  Trash2,
  X,
  XCircle,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  ApiError,
  capturePageSnapshot,
  captureWebsiteUrl,
  clearAllExecutions,
  deleteDiscoveredPage,
  deleteExecution,
  deleteSite,
  fetchEventComparison,
  fetchEventEvidence,
  fetchEvents,
  fetchExecutionScreenshots,
  fetchExecutions,
  fetchPageComponents,
  fetchPageEvents,
  fetchPageHashes,
  fetchPageSnapshots,
  fetchPagesOverview,
  fetchSiteDiscoveryStatus,
  fetchSitePages,
  registerSite,
  resolveApiUrl,
  resolveEvidenceImageUrl,
  resolveSnapshotScreenshotUrl,
  startSiteDiscovery,
  updateEventStatus,
} from "../api";
import type {
  CaptureOptionsPayload,
  ChangeEvidenceRecord,
  ChangeEventRecord,
  ChangedRegion,
  DashboardSummary,
  DiscoveredPageRecord,
  EventComparisonResponse,
  EventSeverity,
  EventStatus,
  ExecutionRecord,
  HealthResponse,
  MonitorHealthResponse,
  PageComponentsResponse,
  PageDiscoveryStatus,
  PageHashesResponse,
  PageOverviewRecord,
  PageSnapshotSummary,
  RegisteredSite,
  ScreenshotItem,
} from "../types";
import { DeleteConfirmModal } from "./DashboardModals";

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function formatIntervalSeconds(seconds: number | null | undefined): string {
  if (!seconds) return "—";
  if (seconds < 60) return `${seconds}s`;
  if (seconds % 3600 === 0) return `${seconds / 3600}h`;
  if (seconds % 60 === 0) return `${seconds / 60}m`;
  return `${seconds}s`;
}

export function shortHash(value: string | null | undefined, len = 12): string {
  if (!value) return "—";
  return value.length > len ? `${value.slice(0, len)}…` : value;
}

export function SeverityBadge({ severity }: { severity: EventSeverity | string }) {
  const styles: Record<string, string> = {
    critical: "bg-rose-50 text-rose-700 ring-rose-200",
    major: "bg-orange-50 text-orange-700 ring-orange-200",
    moderate: "bg-amber-50 text-amber-700 ring-amber-200",
    minor: "bg-sky-50 text-sky-700 ring-sky-200",
  };
  const cls = styles[severity] ?? "bg-slate-100 text-slate-700 ring-slate-200";
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold capitalize ring-1 ${cls}`}>
      {severity}
    </span>
  );
}

export function EventStatusBadge({ status }: { status: EventStatus | string }) {
  const styles: Record<string, string> = {
    new: "bg-teal-50 text-teal-700 ring-teal-200",
    acknowledged: "bg-sky-50 text-sky-700 ring-sky-200",
    resolved: "bg-emerald-50 text-emerald-700 ring-emerald-200",
    ignored: "bg-slate-100 text-slate-600 ring-slate-200",
  };
  const cls = styles[status] ?? "bg-slate-100 text-slate-700 ring-slate-200";
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium capitalize ring-1 ${cls}`}>
      {status}
    </span>
  );
}

function SiteStatusBadge({ status }: { status: string }) {
  if (status === "completed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700 ring-1 ring-emerald-200">
        <CheckCircle2 className="h-3.5 w-3.5" />
        Completed
      </span>
    );
  }
  if (status === "discovering") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-medium text-sky-700 ring-1 ring-sky-200">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        Discovering
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700 ring-1 ring-rose-200">
        <XCircle className="h-3.5 w-3.5" />
        Failed
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700 ring-1 ring-slate-200">
      <Clock className="h-3.5 w-3.5" />
      Registered
    </span>
  );
}

// ---------------------------------------------------------------------------
// 1. Dashboard Overview
// ---------------------------------------------------------------------------

export function DashboardOverview({
  summary,
  loading,
  error,
  onRefresh,
  onNavigate,
  onOpenEventEvidence,
  onFilterSeverity,
  onOpenRegisterModal,
  onOpenCaptureModal,
  onOpenClearModal,
}: {
  summary: DashboardSummary | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
  onNavigate: (tab: "websites" | "pages" | "monitoring" | "events" | "evidence" | "snapshots" | "settings") => void;
  onOpenEventEvidence: (eventId: string) => void;
  onFilterSeverity: (severity: EventSeverity) => void;
  onOpenRegisterModal: () => void;
  onOpenCaptureModal: () => void;
  onOpenClearModal: () => void;
}) {
  const sev = summary?.events_by_severity ?? {};

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Monitoring Overview</h2>
          <p className="text-sm text-slate-500">
            Live site discovery, page checks, and confirmed change events from SQLite.
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={loading}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 shadow-sm transition hover:bg-slate-50 disabled:opacity-60"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {/* Quick Actions Bar */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
        <button
          type="button"
          onClick={onOpenRegisterModal}
          className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-3.5 py-2 text-xs font-medium text-white shadow-sm transition hover:bg-teal-500"
        >
          <Globe className="h-3.5 w-3.5" />
          Register Website
        </button>
        <button
          type="button"
          onClick={onOpenCaptureModal}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-medium text-white shadow-sm transition hover:bg-sky-500"
        >
          <Camera className="h-3.5 w-3.5" />
          Capture Snapshot
        </button>
        <button
          type="button"
          onClick={() => onNavigate("pages")}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
        >
          <Layers className="h-3.5 w-3.5 text-sky-600" />
          View Pages
        </button>
        <button
          type="button"
          onClick={() => onNavigate("events")}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
        >
          <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
          View Changes
        </button>
        <button
          type="button"
          onClick={onOpenClearModal}
          className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs font-medium text-rose-700 transition hover:bg-rose-100"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Clear Database
        </button>
      </div>

      {error && (
        <div className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
          <span>{error}</span>
        </div>
      )}

      {/* Primary KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <button
          type="button"
          onClick={() => onNavigate("websites")}
          className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:border-teal-300"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Registered Websites</span>
            <Globe className="h-4 w-4 text-teal-600" />
          </div>
          <p className="mt-2 text-2xl font-semibold text-slate-900">{summary?.total_sites ?? 0}</p>
          <p className="mt-1 text-xs text-slate-500">
            {summary?.discovering_sites ? `${summary.discovering_sites} discovering now` : "Ready for crawl"}
          </p>
        </button>

        <button
          type="button"
          onClick={() => onNavigate("pages")}
          className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:border-teal-300"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Discovered Pages</span>
            <Layers className="h-4 w-4 text-sky-600" />
          </div>
          <p className="mt-2 text-2xl font-semibold text-slate-900">
            {summary?.total_discovered_pages ?? 0}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            {summary?.total_failed_pages ?? 0} failed / inaccessible
          </p>
        </button>

        <button
          type="button"
          onClick={() => onNavigate("monitoring")}
          className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:border-teal-300"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Active Monitoring Targets</span>
            <Activity className="h-4 w-4 text-emerald-600" />
          </div>
          <p className="mt-2 text-2xl font-semibold text-slate-900">{summary?.active_targets ?? 0}</p>
          <p className="mt-1 text-xs text-slate-500">{summary?.total_targets ?? 0} total configured</p>
        </button>

        <button
          type="button"
          onClick={() => onNavigate("events")}
          className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:border-teal-300"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Total Detected Events</span>
            <AlertTriangle className="h-4 w-4 text-amber-600" />
          </div>
          <p className="mt-2 text-2xl font-semibold text-slate-900">{summary?.total_events ?? 0}</p>
          <p className="mt-1 text-xs text-slate-500">
            {summary?.events_by_status?.new ?? 0} unreviewed (new)
          </p>
        </button>
      </div>

      {/* Severity Breakdown */}
      <div className="grid gap-3 sm:grid-cols-4">
        {(
          [
            { key: "critical", label: "Critical", ring: "border-rose-200 bg-rose-50/70 text-rose-800" },
            { key: "major", label: "Major", ring: "border-orange-200 bg-orange-50/70 text-orange-800" },
            { key: "moderate", label: "Moderate", ring: "border-amber-200 bg-amber-50/70 text-amber-800" },
            { key: "minor", label: "Minor", ring: "border-sky-200 bg-sky-50/70 text-sky-800" },
          ] as const
        ).map((item) => (
          <button
            key={item.key}
            type="button"
            onClick={() => onFilterSeverity(item.key)}
            className={`flex items-center justify-between rounded-xl border px-4 py-3 text-left transition hover:shadow-sm ${item.ring}`}
          >
            <span className="text-xs font-semibold uppercase tracking-wide">{item.label} Events</span>
            <span className="text-lg font-bold">{sev[item.key] ?? 0}</span>
          </button>
        ))}
      </div>

      {/* Recent Changes & Latest Monitoring Activity */}
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">Recent Changes</h3>
            <button
              type="button"
              onClick={() => onNavigate("events")}
              className="text-xs font-medium text-teal-700 hover:underline"
            >
              View all events
            </button>
          </div>
          {!summary || summary.recent_events.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
              No confirmed change events recorded yet.
            </div>
          ) : (
            <div className="divide-y divide-slate-100">
              {summary.recent_events.map((ev) => (
                <div key={ev.event_id} className="flex items-start justify-between gap-3 py-3 first:pt-0 last:pb-0">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <SeverityBadge severity={ev.severity} />
                      <span className="text-xs font-semibold text-slate-900">
                        {ev.change_category.replace(/_/g, " ")}
                      </span>
                      <EventStatusBadge status={ev.status} />
                    </div>
                    <p className="truncate text-xs text-slate-600">{ev.classification_reason}</p>
                    <p className="text-[11px] text-slate-400">
                      Component: {ev.changed_component} · {formatDateTime(ev.detected_at)}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => onOpenEventEvidence(ev.event_id)}
                    className="shrink-0 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-teal-700 hover:bg-teal-50"
                  >
                    Evidence
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">Latest Monitoring Activity</h3>
            <button
              type="button"
              onClick={() => onNavigate("monitoring")}
              className="text-xs font-medium text-teal-700 hover:underline"
            >
              Open monitoring
            </button>
          </div>
          {!summary || summary.recent_checks.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-xs text-slate-500">
              No monitoring checks executed yet.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 text-slate-500">
                    <th className="pb-2 font-medium">Page URL</th>
                    <th className="pb-2 font-medium">Result</th>
                    <th className="pb-2 font-medium">Time</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {summary.recent_checks.map((chk) => (
                    <tr key={chk.check_id}>
                      <td className="max-w-[220px] truncate py-2.5 pr-3 font-medium text-slate-800" title={chk.url}>
                        {chk.url}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span
                          className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${
                            chk.status === "changed"
                              ? "bg-amber-50 text-amber-700 ring-1 ring-amber-200"
                              : chk.status === "failed" || chk.status === "blocked"
                                ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                                : "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                          }`}
                        >
                          {chk.status.replace(/_/g, " ")}
                        </span>
                      </td>
                      <td className="whitespace-nowrap py-2.5 text-slate-500">
                        {formatDateTime(chk.checked_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 2. Website Management
// ---------------------------------------------------------------------------

export function WebsitesManager({
  sites,
  onSitesChanged,
  onOpenSnapshot,
  onViewAllPages,
  onOpenRegisterModal,
}: {
  sites: RegisteredSite[];
  onSitesChanged: () => Promise<void> | void;
  onOpenSnapshot: (pageId: string) => void;
  onViewAllPages: (siteId: string) => void;
  onOpenRegisterModal?: () => void;
}) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [maxPages, setMaxPages] = useState(25);
  const [intervalSeconds, setIntervalSeconds] = useState(40);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(null);

  const [selectedSiteId, setSelectedSiteId] = useState<string | null>(sites[0]?.site_id ?? null);
  const [sitePages, setSitePages] = useState<DiscoveredPageRecord[]>([]);
  const [loadingPages, setLoadingPages] = useState(false);
  const [discoveringIds, setDiscoveringIds] = useState<Record<string, boolean>>({});
  const [discoverMaxPages, setDiscoverMaxPages] = useState(25);
  const [discoverInterval, setDiscoverInterval] = useState(40);
  const [siteToDelete, setSiteToDelete] = useState<RegisteredSite | null>(null);
  const [deletingSite, setDeletingSite] = useState(false);
  const [deleteSiteError, setDeleteSiteError] = useState<string | null>(null);

  const selectedSite = useMemo(
    () => sites.find((s) => s.site_id === selectedSiteId) ?? null,
    [sites, selectedSiteId]
  );

  useEffect(() => {
    if (sites.length === 0) {
      setSelectedSiteId(null);
    } else if (!selectedSiteId || !sites.some((s) => s.site_id === selectedSiteId)) {
      setSelectedSiteId(sites[0].site_id);
    }
  }, [sites, selectedSiteId]);

  useEffect(() => {
    if (selectedSite) {
      setDiscoverMaxPages(selectedSite.max_pages);
      setDiscoverInterval(selectedSite.monitor_interval_seconds);
    }
  }, [selectedSite?.site_id]);

  const loadSelectedPages = useCallback(async (siteId: string) => {
    setLoadingPages(true);
    try {
      const res = await fetchSitePages(siteId);
      setSitePages(res.pages);
    } catch {
      setSitePages([]);
    } finally {
      setLoadingPages(false);
    }
  }, []);

  useEffect(() => {
    if (selectedSiteId) {
      void loadSelectedPages(selectedSiteId);
    } else {
      setSitePages([]);
    }
  }, [selectedSiteId, loadSelectedPages]);

  // Poll discovery progress while any site is discovering
  useEffect(() => {
    const activeSites = sites.filter((s) => s.status === "discovering" || discoveringIds[s.site_id]);
    if (activeSites.length === 0) return;

    const timer = window.setInterval(async () => {
      let finishedAny = false;
      for (const site of activeSites) {
        try {
          const st = await fetchSiteDiscoveryStatus(site.site_id);
          if (st.status !== "discovering") {
            finishedAny = true;
            setDiscoveringIds((prev) => ({ ...prev, [site.site_id]: false }));
          }
        } catch {
          // ignore transient poll errors
        }
      }
      await onSitesChanged();
      if (selectedSiteId) {
        await loadSelectedPages(selectedSiteId);
      }
      if (finishedAny) {
        setFeedback({ type: "success", message: "Website discovery finished and pages registered for monitoring." });
      }
    }, 1500);

    return () => window.clearInterval(timer);
  }, [sites, discoveringIds, onSitesChanged, selectedSiteId, loadSelectedPages]);

  const handleRegister = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = url.trim();
    if (!trimmed) return;
    setSubmitting(true);
    setFeedback(null);
    try {
      const created = await registerSite({
        url: trimmed,
        name: name.trim() || undefined,
        max_pages: maxPages,
        monitor_interval_seconds: intervalSeconds,
      });
      setUrl("");
      setName("");
      setSelectedSiteId(created.site_id);
      await onSitesChanged();
      setFeedback({
        type: "success",
        message: `Registered ${created.name} (${created.base_url}).`,
      });
    } catch (err) {
      const msg =
        err instanceof ApiError && err.status === 409
          ? `${err.message} Duplicate websites are not permitted.`
          : err instanceof Error
            ? err.message
            : "Failed to register website.";
      setFeedback({ type: "error", message: msg });
    } finally {
      setSubmitting(false);
    }
  };

  const handleStartDiscovery = async (site: RegisteredSite) => {
    setFeedback(null);
    setDiscoveringIds((prev) => ({ ...prev, [site.site_id]: true }));
    try {
      await startSiteDiscovery(site.site_id, {
        max_pages: site.site_id === selectedSiteId ? discoverMaxPages : site.max_pages,
        monitor_interval_seconds:
          site.site_id === selectedSiteId ? discoverInterval : site.monitor_interval_seconds,
        register_for_monitoring: true,
        background: true,
      });
      await onSitesChanged();
    } catch (err) {
      setDiscoveringIds((prev) => ({ ...prev, [site.site_id]: false }));
      setFeedback({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to start discovery.",
      });
    }
  };

  const failedPages = sitePages.filter((p) => p.discovery_status === "failed");

  return (
    <div className="space-y-6">
      {/* Register Website Card */}
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="text-base font-semibold text-slate-900">Register Website for Discovery</h2>
        <p className="mt-1 text-xs text-slate-500">
          Add a website base URL, configure page limits and monitoring interval, and crawl internal pages automatically.
        </p>

        <form onSubmit={handleRegister} className="mt-4 grid gap-3 sm:grid-cols-12">
          <div className="sm:col-span-5">
            <label className="mb-1 block text-xs font-medium text-slate-600">Website URL</label>
            <input
              type="url"
              required
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
            />
          </div>
          <div className="sm:col-span-3">
            <label className="mb-1 block text-xs font-medium text-slate-600">Display Name (optional)</label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Demo Store"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
            />
          </div>
          <div className="sm:col-span-2">
            <label className="mb-1 block text-xs font-medium text-slate-600">Max Pages</label>
            <input
              type="number"
              min={1}
              max={200}
              value={maxPages}
              onChange={(e) => setMaxPages(Math.max(1, Math.min(200, Number(e.target.value) || 25)))}
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-500 focus:outline-none"
            />
          </div>
          <div className="sm:col-span-2">
            <label className="mb-1 block text-xs font-medium text-slate-600">Interval (sec)</label>
            <input
              type="number"
              min={1}
              value={intervalSeconds}
              onChange={(e) => setIntervalSeconds(Math.max(1, Number(e.target.value) || 40))}
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-500 focus:outline-none"
            />
          </div>
          <div className="sm:col-span-12 flex justify-end">
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-2 rounded-lg bg-teal-600 px-4 py-2 text-sm font-medium text-white shadow-sm transition hover:bg-teal-500 disabled:opacity-60"
            >
              {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Globe className="h-4 w-4" />}
              Register Website
            </button>
          </div>
        </form>

        {feedback && (
          <div
            className={`mt-4 flex items-start gap-2 rounded-lg border px-3.5 py-2.5 text-xs ${
              feedback.type === "success"
                ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                : "border-rose-200 bg-rose-50 text-rose-800"
            }`}
          >
            {feedback.type === "success" ? (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            ) : (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            )}
            <span>{feedback.message}</span>
          </div>
        )}
      </div>

      {/* Websites List + Detail */}
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="lg:col-span-5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-900">Registered Websites ({sites.length})</h3>
            {onOpenRegisterModal && (
              <button
                type="button"
                onClick={onOpenRegisterModal}
                className="inline-flex items-center gap-1 rounded-lg border border-teal-200 bg-teal-50 px-2.5 py-1 text-xs font-medium text-teal-800 hover:bg-teal-100"
              >
                <Globe className="h-3.5 w-3.5" />
                Register &amp; Crawl Modal
              </button>
            )}
          </div>
          {sites.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center text-xs text-slate-500">
              No websites registered yet. Register a URL above to begin discovery.
            </div>
          ) : (
            <div className="space-y-2.5">
              {sites.map((site) => {
                const isSelected = site.site_id === selectedSiteId;
                const isRunning = site.status === "discovering" || discoveringIds[site.site_id];
                return (
                  <div
                    key={site.site_id}
                    onClick={() => setSelectedSiteId(site.site_id)}
                    className={`cursor-pointer rounded-xl border p-4 shadow-sm transition ${
                      isSelected
                        ? "border-teal-500 bg-teal-50/40 ring-1 ring-teal-500/30"
                        : "border-slate-200 bg-white hover:border-slate-300"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-semibold text-slate-900">{site.name}</p>
                        <p className="truncate text-xs text-slate-500">{site.base_url}</p>
                      </div>
                      <SiteStatusBadge status={isRunning ? "discovering" : site.status} />
                    </div>
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
                      <span>
                        {site.pages_discovered} pages · {site.pages_failed} failed · {site.pages_monitored} monitored
                      </span>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={isRunning}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleStartDiscovery(site);
                          }}
                          className="inline-flex items-center gap-1 rounded-md bg-sky-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-60"
                        >
                          {isRunning ? <Loader2 className="h-3 w-3 animate-spin" /> : <Play className="h-3 w-3" />}
                          {isRunning ? "Discovering…" : "Discover"}
                        </button>
                        <button
                          type="button"
                          title="Delete Website"
                          onClick={(e) => {
                            e.stopPropagation();
                            setDeleteSiteError(null);
                            setSiteToDelete(site);
                          }}
                          className="inline-flex items-center rounded-md border border-rose-200 bg-white p-1 text-rose-600 hover:bg-rose-50"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Selected Website Details & Pages */}
        <div className="lg:col-span-7">
          {!selectedSite ? (
            <div className="rounded-xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-500">
              Select a registered website to view details and discovered pages.
            </div>
          ) : (
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-5">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
                <div>
                  <div className="flex items-center gap-2">
                    <h3 className="text-base font-semibold text-slate-900">{selectedSite.name}</h3>
                    <SiteStatusBadge status={selectedSite.status} />
                  </div>
                  <p className="mt-1 text-xs text-slate-500">{selectedSite.base_url}</p>
                  <p className="mt-1 text-[11px] text-slate-400">
                    Created {formatDateTime(selectedSite.created_at)}
                    {selectedSite.discovery_completed_at
                      ? ` · Last crawl ${formatDateTime(selectedSite.discovery_completed_at)}`
                      : ""}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onViewAllPages(selectedSite.site_id)}
                    className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-teal-700 hover:bg-teal-50"
                  >
                    Open in Discovered Pages
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setDeleteSiteError(null);
                      setSiteToDelete(selectedSite);
                    }}
                    className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    Delete Website
                  </button>
                </div>
              </div>

              {/* Discovery configuration & trigger */}
              <div className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50 p-3.5 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-slate-600">
                    Max Discovery Pages
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={200}
                    value={discoverMaxPages}
                    onChange={(e) => setDiscoverMaxPages(Math.max(1, Math.min(200, Number(e.target.value) || 25)))}
                    className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-slate-600">
                    Monitoring Interval (sec)
                  </label>
                  <input
                    type="number"
                    min={1}
                    value={discoverInterval}
                    onChange={(e) => setDiscoverInterval(Math.max(1, Number(e.target.value) || 40))}
                    className="w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900"
                  />
                </div>
                <div className="flex items-end">
                  <button
                    type="button"
                    disabled={selectedSite.status === "discovering" || discoveringIds[selectedSite.site_id]}
                    onClick={() => void handleStartDiscovery(selectedSite)}
                    className="inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-500 disabled:opacity-60"
                  >
                    {selectedSite.status === "discovering" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Play className="h-3.5 w-3.5" />
                    )}
                    Start Discovery
                  </button>
                </div>
              </div>

              {selectedSite.discovery_error && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                  Discovery error: {selectedSite.discovery_error}
                </div>
              )}

              {failedPages.length > 0 && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-800">
                  {failedPages.length} failed / inaccessible link(s) found during crawl (shown below).
                </div>
              )}

              <div>
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Discovered &amp; Failed Pages ({sitePages.length})
                </h4>
                {loadingPages ? (
                  <div className="flex items-center gap-2 py-6 text-xs text-slate-500">
                    <Loader2 className="h-4 w-4 animate-spin" />
                    Loading discovered pages…
                  </div>
                ) : sitePages.length === 0 ? (
                  <p className="py-4 text-xs text-slate-500">
                    No pages discovered yet. Click Start Discovery above.
                  </p>
                ) : (
                  <div className="max-h-96 overflow-y-auto rounded-lg border border-slate-200">
                    <table className="w-full text-left text-xs">
                      <thead className="sticky top-0 bg-slate-50 text-slate-600">
                        <tr className="border-b border-slate-200">
                          <th className="px-3 py-2 font-medium">Page</th>
                          <th className="px-3 py-2 font-medium">Depth</th>
                          <th className="px-3 py-2 font-medium">Status</th>
                          <th className="px-3 py-2 text-right font-medium">Inspect</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {sitePages.map((p) => (
                          <tr key={p.page_id} className="hover:bg-slate-50/70">
                            <td className="max-w-[260px] px-3 py-2">
                              <p className="truncate font-medium text-slate-900">{p.title || p.url}</p>
                              <p className="truncate text-[11px] text-slate-500">{p.url}</p>
                              {p.error_details && (
                                <p className="truncate text-[11px] text-rose-600">{p.error_details}</p>
                              )}
                            </td>
                            <td className="px-3 py-2 text-slate-600">{p.crawl_depth}</td>
                            <td className="px-3 py-2">
                              <span
                                className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                  p.discovery_status === "discovered"
                                    ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                                    : "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                                }`}
                              >
                                {p.discovery_status}
                                {p.http_status ? ` (${p.http_status})` : ""}
                              </span>
                            </td>
                            <td className="px-3 py-2 text-right">
                              {p.discovery_status === "discovered" && (
                                <button
                                  type="button"
                                  onClick={() => onOpenSnapshot(p.page_id)}
                                  className="text-xs font-medium text-teal-700 hover:underline"
                                >
                                  Snapshots
                                </button>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      <DeleteConfirmModal
        open={siteToDelete !== null}
        title="Delete Registered Website"
        subjectLabel={siteToDelete ? `${siteToDelete.name} (${siteToDelete.base_url})` : ""}
        consequences={[
          "Website registration and crawl configuration",
          "All discovered pages and monitoring target schedules",
          "All stored DOM snapshots, change events, and screenshot evidence files",
        ]}
        confirmLabel="Delete Website"
        loading={deletingSite}
        error={deleteSiteError}
        onClose={() => setSiteToDelete(null)}
        onConfirm={async () => {
          if (!siteToDelete) return;
          setDeletingSite(true);
          setDeleteSiteError(null);
          try {
            const res = await deleteSite(siteToDelete.site_id);
            setFeedback({
              type: "success",
              message: `Deleted '${siteToDelete.name}' (${res.deleted_pages} pages, ${res.deleted_snapshots} snapshots, ${res.deleted_events} events).`,
            });
            setSiteToDelete(null);
            await onSitesChanged();
          } catch (err) {
            setDeleteSiteError(err instanceof Error ? err.message : "Failed to delete website.");
          } finally {
            setDeletingSite(false);
          }
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 3. Discovered Pages View (Paginated)
// ---------------------------------------------------------------------------

export function DiscoveredPagesView({
  sites,
  initialSiteId,
  onOpenSnapshots,
  onOpenEvents,
  onOpenMonitoring,
  onPagesChanged,
}: {
  sites: RegisteredSite[];
  initialSiteId?: string | null;
  onOpenSnapshots: (pageId: string) => void;
  onOpenEvents: (pageId: string) => void;
  onOpenMonitoring: (targetId: string) => void;
  onPagesChanged?: () => Promise<void> | void;
}) {
  const [siteFilter, setSiteFilter] = useState(initialSiteId ?? "");
  const [statusFilter, setStatusFilter] = useState<"" | PageDiscoveryStatus>("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 15;

  const [pages, setPages] = useState<PageOverviewRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [checkingPageId, setCheckingPageId] = useState<string | null>(null);
  const [captureFeedback, setCaptureFeedback] = useState<string | null>(null);
  const [pageToDelete, setPageToDelete] = useState<PageOverviewRecord | null>(null);
  const [deletingPage, setDeletingPage] = useState(false);
  const [deletePageError, setDeletePageError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (initialSiteId !== undefined) {
      setSiteFilter(initialSiteId ?? "");
      setOffset(0);
    }
  }, [initialSiteId]);

  const loadPages = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchPagesOverview({
        site_id: siteFilter || undefined,
        discovery_status: statusFilter || undefined,
        search: search.trim() || undefined,
        limit,
        offset,
      });
      setPages(res.pages);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load discovered pages.");
    } finally {
      setLoading(false);
    }
  }, [siteFilter, statusFilter, search, offset]);

  useEffect(() => {
    void loadPages();
  }, [loadPages]);

  const handleQuickCapture = async (page: PageOverviewRecord) => {
    setCheckingPageId(page.page_id);
    setError(null);
    setCaptureFeedback(null);
    try {
      const res = await capturePageSnapshot(page.page_id);
      setCaptureFeedback(
        `Captured ${res.final_url}: status '${res.capture_status}'${
          res.snapshot_id ? `, snapshot v${res.version_number} (${shortHash(res.page_hash, 12)})` : ""
        }${res.meaningful_changes_detected ? " — Meaningful changes detected!" : ""}`
      );
      await loadPages();
      if (onPagesChanged) await onPagesChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to capture snapshot.");
    } finally {
      setCheckingPageId(null);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Discovered Pages</h2>
          <p className="text-sm text-slate-500">
            All crawled internal pages across registered websites, including failed/inaccessible links.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadPages()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {/* Filters */}
      <div className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:grid-cols-12">
        <div className="sm:col-span-4">
          <label className="mb-1 block text-xs font-medium text-slate-600">Website</label>
          <select
            value={siteFilter}
            onChange={(e) => {
              setSiteFilter(e.target.value);
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
          >
            <option value="">All Websites</option>
            {sites.map((s) => (
              <option key={s.site_id} value={s.site_id}>
                {s.name} ({s.domain})
              </option>
            ))}
          </select>
        </div>
        <div className="sm:col-span-3">
          <label className="mb-1 block text-xs font-medium text-slate-600">Discovery Status</label>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value as "" | PageDiscoveryStatus);
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
          >
            <option value="">All Statuses</option>
            <option value="discovered">Discovered</option>
            <option value="failed">Failed / Inaccessible</option>
          </select>
        </div>
        <div className="sm:col-span-5">
          <label className="mb-1 block text-xs font-medium text-slate-600">Search URL or Title</label>
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
            <input
              type="text"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setOffset(0);
              }}
              placeholder="Filter by URL, page title, or website…"
              className="w-full rounded-lg border border-slate-300 bg-white py-2 pl-8 pr-3 text-xs text-slate-900 placeholder-slate-400"
            />
          </div>
        </div>
      </div>

      {captureFeedback && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-900">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
          <span>{captureFeedback}</span>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          {error}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
              <tr>
                <th className="px-4 py-3 font-medium">Page</th>
                <th className="px-4 py-3 font-medium">Website</th>
                <th className="px-4 py-3 font-medium">Depth</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Interval</th>
                <th className="px-4 py-3 font-medium">Snapshots / Events</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading && pages.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-10 text-center text-slate-500">
                    Loading discovered pages…
                  </td>
                </tr>
              ) : pages.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-10 text-center text-slate-500">
                    No matching pages found.
                  </td>
                </tr>
              ) : (
                pages.map((p) => (
                  <tr key={p.page_id} className="hover:bg-slate-50/70">
                    <td className="max-w-[280px] px-4 py-3">
                      <p className="truncate font-medium text-slate-900">{p.title || "(Untitled)"}</p>
                      <p className="truncate text-[11px] text-slate-500">{p.url}</p>
                      {p.error_details && (
                        <p className="truncate text-[11px] text-rose-600">{p.error_details}</p>
                      )}
                    </td>
                    <td className="px-4 py-3 text-slate-700">{p.site_name}</td>
                    <td className="px-4 py-3 text-slate-600">{p.crawl_depth}</td>
                    <td className="px-4 py-3">
                      <span
                        className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${
                          p.discovery_status === "discovered"
                            ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                            : "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                        }`}
                      >
                        {p.discovery_status}
                        {p.http_status ? ` (${p.http_status})` : ""}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-slate-600">
                      {p.monitoring_enabled ? formatIntervalSeconds(p.interval_seconds) : "Disabled"}
                    </td>
                    <td className="px-4 py-3 text-slate-600">
                      {p.snapshot_count} snap · {p.event_count} evt
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right space-x-1.5">
                      <button
                        type="button"
                        disabled={checkingPageId === p.page_id}
                        onClick={() => void handleQuickCapture(p)}
                        className="rounded border border-teal-200 bg-teal-50 px-2 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                      >
                        {checkingPageId === p.page_id ? "Capturing…" : "Capture"}
                      </button>
                      {p.monitor_target_id && (
                        <button
                          type="button"
                          onClick={() => onOpenMonitoring(p.monitor_target_id!)}
                          className="rounded border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                        >
                          Monitor
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => onOpenSnapshots(p.page_id)}
                        className="rounded border border-slate-200 px-2 py-1 text-[11px] font-medium text-sky-700 hover:bg-sky-50"
                      >
                        Inspect Page
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenEvents(p.page_id)}
                        className="rounded border border-slate-200 px-2 py-1 text-[11px] font-medium text-amber-700 hover:bg-amber-50"
                      >
                        Events
                      </button>
                      <button
                        type="button"
                        title="Delete Page"
                        onClick={() => {
                          setDeletePageError(null);
                          setPageToDelete(p);
                        }}
                        className="inline-flex items-center rounded border border-rose-200 p-1 text-rose-600 hover:bg-rose-50"
                      >
                        <Trash2 className="h-3 w-3" />
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
          <span>
            Showing {total === 0 ? 0 : offset + 1}–{Math.min(offset + limit, total)} of {total}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - limit))}
              className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2.5 py-1 hover:bg-slate-100 disabled:opacity-50"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              Prev
            </button>
            <button
              type="button"
              disabled={offset + limit >= total}
              onClick={() => setOffset(offset + limit)}
              className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2.5 py-1 hover:bg-slate-100 disabled:opacity-50"
            >
              Next
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>

      <DeleteConfirmModal
        open={pageToDelete !== null}
        title="Delete Discovered Page"
        subjectLabel={pageToDelete ? `${pageToDelete.title || "(Untitled)"} — ${pageToDelete.url}` : ""}
        consequences={[
          "Discovered page record and monitoring schedule for this URL",
          "All DOM snapshots captured for this page",
          "All change events and before/after/diff screenshot evidence for this page",
        ]}
        confirmLabel="Delete Page"
        loading={deletingPage}
        error={deletePageError}
        onClose={() => setPageToDelete(null)}
        onConfirm={async () => {
          if (!pageToDelete) return;
          setDeletingPage(true);
          setDeletePageError(null);
          try {
            const res = await deleteDiscoveredPage(pageToDelete.page_id);
            setCaptureFeedback(
              `Deleted page (${res.deleted_snapshots} snapshots, ${res.deleted_events} events removed).`
            );
            setPageToDelete(null);
            await loadPages();
            if (onPagesChanged) await onPagesChanged();
          } catch (err) {
            setDeletePageError(err instanceof Error ? err.message : "Failed to delete page.");
          } finally {
            setDeletingPage(false);
          }
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 4. Change Events Dashboard
// ---------------------------------------------------------------------------

export function ChangeEventsView({
  sites,
  initialSiteId,
  initialPageId,
  initialSeverity,
  onViewEvidence,
  onInspectSnapshot,
}: {
  sites: RegisteredSite[];
  initialSiteId?: string | null;
  initialPageId?: string | null;
  initialSeverity?: EventSeverity | "";
  onViewEvidence: (eventId: string) => void;
  onInspectSnapshot: (pageId: string) => void;
}) {
  const [siteFilter, setSiteFilter] = useState(initialSiteId ?? "");
  const [pageFilter, setPageFilter] = useState(initialPageId ?? "");
  const [severityFilter, setSeverityFilter] = useState<"" | EventSeverity>(initialSeverity ?? "");
  const [statusFilter, setStatusFilter] = useState<"" | EventStatus>("");
  const [searchText, setSearchText] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 20;

  const [pagesLookup, setPagesLookup] = useState<PageOverviewRecord[]>([]);
  const [events, setEvents] = useState<ChangeEventRecord[]>([]);
  const [selectedEvent, setSelectedEvent] = useState<ChangeEventRecord | null>(null);
  const [loading, setLoading] = useState(false);
  const [updatingStatus, setUpdatingStatus] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (initialPageId !== undefined) {
      setPageFilter(initialPageId ?? "");
      setOffset(0);
    }
  }, [initialPageId]);

  useEffect(() => {
    if (initialSeverity !== undefined) {
      setSeverityFilter(initialSeverity);
      setOffset(0);
    }
  }, [initialSeverity]);

  useEffect(() => {
    fetchPagesOverview({ site_id: siteFilter || undefined, limit: 200, offset: 0 })
      .then((res) => setPagesLookup(res.pages))
      .catch(() => setPagesLookup([]));
  }, [siteFilter]);

  const loadEvents = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchEvents({
        site_id: siteFilter || undefined,
        page_id: pageFilter || undefined,
        severity: severityFilter || undefined,
        status: statusFilter || undefined,
        limit,
        offset,
      });
      setEvents(res.events);
      setSelectedEvent((prev) =>
        prev ? res.events.find((e) => e.event_id === prev.event_id) ?? res.events[0] ?? null : res.events[0] ?? null
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load change events.");
    } finally {
      setLoading(false);
    }
  }, [siteFilter, pageFilter, severityFilter, statusFilter, offset]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  const pageMap = useMemo(() => {
    const map: Record<string, PageOverviewRecord> = {};
    for (const p of pagesLookup) {
      map[p.page_id] = p;
      if (p.monitor_target_id) map[p.monitor_target_id] = p;
    }
    return map;
  }, [pagesLookup]);

  const siteMap = useMemo(() => {
    const map: Record<string, RegisteredSite> = {};
    for (const s of sites) map[s.site_id] = s;
    return map;
  }, [sites]);

  const filteredEvents = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    if (!q) return events;
    return events.filter((ev) => {
      const page = pageMap[ev.page_id];
      const site = ev.site_id ? siteMap[ev.site_id] : undefined;
      return (
        ev.event_id.toLowerCase().includes(q) ||
        ev.change_category.toLowerCase().includes(q) ||
        ev.changed_component.toLowerCase().includes(q) ||
        ev.classification_reason.toLowerCase().includes(q) ||
        (page?.url.toLowerCase().includes(q) ?? false) ||
        (site?.name.toLowerCase().includes(q) ?? false)
      );
    });
  }, [events, searchText, pageMap, siteMap]);

  const handleStatusChange = async (eventId: string, nextStatus: EventStatus) => {
    setUpdatingStatus(true);
    try {
      const updated = await updateEventStatus(eventId, nextStatus);
      setEvents((prev) => prev.map((e) => (e.event_id === eventId ? updated : e)));
      setSelectedEvent((prev) => (prev?.event_id === eventId ? updated : prev));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update event status.");
    } finally {
      setUpdatingStatus(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Change Events</h2>
          <p className="text-sm text-slate-500">
            Confirmed DOM, entity, and layout changes with severity classifications and snapshot references.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadEvents()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {/* Filters */}
      <div className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:grid-cols-12">
        <div className="sm:col-span-3">
          <label className="mb-1 block text-xs font-medium text-slate-600">Website</label>
          <select
            value={siteFilter}
            onChange={(e) => {
              setSiteFilter(e.target.value);
              setPageFilter("");
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
          >
            <option value="">All Websites</option>
            {sites.map((s) => (
              <option key={s.site_id} value={s.site_id}>
                {s.name}
              </option>
            ))}
          </select>
        </div>
        <div className="sm:col-span-3">
          <label className="mb-1 block text-xs font-medium text-slate-600">Page</label>
          <select
            value={pageFilter}
            onChange={(e) => {
              setPageFilter(e.target.value);
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
          >
            <option value="">All Pages</option>
            {pagesLookup.map((p) => (
              <option key={p.page_id} value={p.page_id}>
                {p.title || p.url}
              </option>
            ))}
          </select>
        </div>
        <div className="sm:col-span-2">
          <label className="mb-1 block text-xs font-medium text-slate-600">Severity</label>
          <select
            value={severityFilter}
            onChange={(e) => {
              setSeverityFilter(e.target.value as "" | EventSeverity);
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
          >
            <option value="">All</option>
            <option value="critical">Critical</option>
            <option value="major">Major</option>
            <option value="moderate">Moderate</option>
            <option value="minor">Minor</option>
          </select>
        </div>
        <div className="sm:col-span-2">
          <label className="mb-1 block text-xs font-medium text-slate-600">Status</label>
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value as "" | EventStatus);
              setOffset(0);
            }}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
          >
            <option value="">All</option>
            <option value="new">New</option>
            <option value="acknowledged">Acknowledged</option>
            <option value="resolved">Resolved</option>
            <option value="ignored">Ignored</option>
          </select>
        </div>
        <div className="sm:col-span-2">
          <label className="mb-1 block text-xs font-medium text-slate-600">Search</label>
          <input
            type="text"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            placeholder="Category, component…"
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
          />
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          {error}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        <div className="lg:col-span-7 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-3.5 py-3 font-medium">Event / Category</th>
                  <th className="px-3.5 py-3 font-medium">Website &amp; Page</th>
                  <th className="px-3.5 py-3 font-medium">Severity</th>
                  <th className="px-3.5 py-3 font-medium">Component</th>
                  <th className="px-3.5 py-3 font-medium">Status</th>
                  <th className="px-3.5 py-3 font-medium">Detected</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredEvents.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-4 py-10 text-center text-slate-500">
                      {loading ? "Loading events…" : "No change events match the selected filters."}
                    </td>
                  </tr>
                ) : (
                  filteredEvents.map((ev) => {
                    const page = pageMap[ev.page_id];
                    const site = ev.site_id ? siteMap[ev.site_id] : undefined;
                    const isSelected = selectedEvent?.event_id === ev.event_id;
                    return (
                      <tr
                        key={ev.event_id}
                        onClick={() => setSelectedEvent(ev)}
                        className={`cursor-pointer transition ${
                          isSelected ? "bg-teal-50/60" : "hover:bg-slate-50"
                        }`}
                      >
                        <td className="px-3.5 py-3">
                          <p className="font-semibold text-slate-900">
                            {ev.change_category.replace(/_/g, " ")}
                          </p>
                          <p className="font-mono text-[10px] text-slate-400">
                            {shortHash(ev.event_id, 10)}
                          </p>
                        </td>
                        <td className="max-w-[180px] px-3.5 py-3">
                          <p className="truncate font-medium text-slate-800">{site?.name ?? "Direct target"}</p>
                          <p className="truncate text-[11px] text-slate-500">{page?.url ?? ev.page_id}</p>
                        </td>
                        <td className="px-3.5 py-3">
                          <SeverityBadge severity={ev.severity} />
                        </td>
                        <td className="px-3.5 py-3 font-mono text-[11px] text-slate-600">
                          {ev.changed_component}
                        </td>
                        <td className="px-3.5 py-3">
                          <EventStatusBadge status={ev.status} />
                        </td>
                        <td className="whitespace-nowrap px-3.5 py-3 text-slate-500">
                          {formatDateTime(ev.detected_at)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
          <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
            <span>Page {Math.floor(offset / limit) + 1}</span>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
                className="rounded border border-slate-200 bg-white px-2.5 py-1 disabled:opacity-50"
              >
                Prev
              </button>
              <button
                type="button"
                disabled={events.length < limit}
                onClick={() => setOffset(offset + limit)}
                className="rounded border border-slate-200 bg-white px-2.5 py-1 disabled:opacity-50"
              >
                Next
              </button>
            </div>
          </div>
        </div>

        {/* Event Detail Panel */}
        <div className="lg:col-span-5">
          {!selectedEvent ? (
            <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-500">
              Select an event to inspect before/after values, snapshots, and evidence.
            </div>
          ) : (
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-2 border-b border-slate-100 pb-3">
                <div>
                  <div className="flex items-center gap-2">
                    <SeverityBadge severity={selectedEvent.severity} />
                    <EventStatusBadge status={selectedEvent.status} />
                  </div>
                  <h3 className="mt-2 text-sm font-semibold text-slate-900">
                    {selectedEvent.change_category.replace(/_/g, " ")}
                  </h3>
                  <p className="mt-0.5 font-mono text-[11px] text-slate-400">
                    Event ID: {selectedEvent.event_id}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => onViewEvidence(selectedEvent.event_id)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-500"
                >
                  <ImageIcon className="h-3.5 w-3.5" />
                  View Evidence
                </button>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
                <p className="font-semibold text-slate-900">Classification Reason</p>
                <p className="mt-1">{selectedEvent.classification_reason}</p>
              </div>

              {/* Snapshot References */}
              <div className="grid gap-2 sm:grid-cols-2 text-xs">
                <div className="rounded-lg border border-slate-200 p-2.5">
                  <span className="text-[11px] text-slate-500">Previous Snapshot</span>
                  <p className="mt-0.5 truncate font-mono text-[11px] text-slate-800">
                    {selectedEvent.previous_snapshot_id}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 p-2.5">
                  <span className="text-[11px] text-slate-500">Current Snapshot</span>
                  <p className="mt-0.5 truncate font-mono text-[11px] text-slate-800">
                    {selectedEvent.current_snapshot_id}
                  </p>
                </div>
              </div>

              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-500">
                  Evidence Status:{" "}
                  <strong className="text-slate-800">{selectedEvent.evidence_status}</strong>
                </span>
                <button
                  type="button"
                  onClick={() => onInspectSnapshot(selectedEvent.page_id)}
                  className="font-medium text-sky-700 hover:underline"
                >
                  Open Snapshot Explorer
                </button>
              </div>

              {/* Status Update Controls */}
              <div>
                <p className="mb-1.5 text-xs font-medium text-slate-600">Update Event Status</p>
                <div className="flex flex-wrap gap-1.5">
                  {(["new", "acknowledged", "resolved", "ignored"] as EventStatus[]).map((st) => (
                    <button
                      key={st}
                      type="button"
                      disabled={updatingStatus || selectedEvent.status === st}
                      onClick={() => void handleStatusChange(selectedEvent.event_id, st)}
                      className={`rounded-md border px-2.5 py-1 text-xs font-medium capitalize transition ${
                        selectedEvent.status === st
                          ? "border-teal-500 bg-teal-50 text-teal-800"
                          : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                      }`}
                    >
                      {st}
                    </button>
                  ))}
                </div>
              </div>

              {/* Before & After Values */}
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-lg border border-slate-200 p-3">
                  <p className="mb-1 text-[11px] font-semibold uppercase text-slate-500">Before Values</p>
                  <pre className="max-h-40 overflow-auto text-[11px] text-slate-700">
                    {JSON.stringify(selectedEvent.before_values, null, 2)}
                  </pre>
                </div>
                <div className="rounded-lg border border-slate-200 p-3">
                  <p className="mb-1 text-[11px] font-semibold uppercase text-slate-500">After Values</p>
                  <pre className="max-h-40 overflow-auto text-[11px] text-slate-700">
                    {JSON.stringify(selectedEvent.after_values, null, 2)}
                  </pre>
                </div>
              </div>

              {selectedEvent.changed_entities.length > 0 && (
                <div>
                  <p className="mb-1.5 text-xs font-semibold text-slate-700">
                    Changed Entities ({selectedEvent.changed_entities.length})
                  </p>
                  <div className="max-h-44 space-y-1.5 overflow-y-auto">
                    {selectedEvent.changed_entities.map((ent, idx) => (
                      <div key={idx} className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px]">
                        <span className="font-semibold text-slate-800">
                          {String(ent.entity_type ?? "entity")} · {String(ent.change_kind ?? "")}
                        </span>{" "}
                        <span className="text-slate-600">{String(ent.entity_key ?? ent.selector ?? "")}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 5. Screenshot Evidence Viewer
// ---------------------------------------------------------------------------

function EvidenceImageCard({
  title,
  src,
  regions,
  showBoxes,
  width,
  height,
  unavailableMessage,
  onZoom,
}: {
  title: string;
  src: string | null;
  regions?: ChangedRegion[];
  showBoxes?: boolean;
  width: number;
  height: number;
  unavailableMessage?: string;
  onZoom: (src: string, title: string) => void;
}) {
  const [failed, setFailed] = useState(false);
  const [natSize, setNatSize] = useState<{ w: number; h: number } | null>(null);

  useEffect(() => {
    setFailed(false);
    setNatSize(null);
  }, [src]);

  const vbWidth = natSize?.w || Math.max(1, width);
  const vbHeight = natSize?.h || Math.max(1, height);

  return (
    <div className="flex flex-col rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-slate-800">{title}</span>
        {src && !failed && (
          <div className="flex items-center gap-1.5">
            {natSize && (
              <span className="text-[10px] font-mono text-slate-400">
                {natSize.w}×{natSize.h}
              </span>
            )}
            <button
              type="button"
              onClick={() => onZoom(src, title)}
              className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50"
            >
              <Maximize2 className="h-3 w-3" />
              Preview
            </button>
            <a
              href={`${src}?download=true`}
              className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-0.5 text-[11px] text-teal-700 hover:bg-teal-50"
            >
              <Download className="h-3 w-3" />
            </a>
          </div>
        )}
      </div>

      {!src || failed ? (
        <div className="flex flex-1 flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 p-6 text-center text-xs text-slate-500 h-[340px]">
          <ImageIcon className="mb-2 h-6 w-6 text-slate-400" />
          <p>{unavailableMessage || "Screenshot unavailable."}</p>
        </div>
      ) : (
        <div
          onClick={() => onZoom(src, title)}
          className="h-[340px] cursor-zoom-in overflow-auto rounded-lg border border-slate-200 bg-slate-100 p-1.5"
        >
          <div className="relative mx-auto w-full">
            <img
              src={src}
              alt={title}
              onLoad={(e) =>
                setNatSize({
                  w: e.currentTarget.naturalWidth,
                  h: e.currentTarget.naturalHeight,
                })
              }
              onError={() => setFailed(true)}
              className="block h-auto w-full rounded"
            />
            {showBoxes && regions && regions.length > 0 && (
              <svg
                viewBox={`0 0 ${vbWidth} ${vbHeight}`}
                preserveAspectRatio="none"
                className="pointer-events-none absolute inset-0 h-full w-full"
              >
                {regions.map((r, idx) => (
                  <rect
                    key={`${r.x}-${r.y}-${idx}`}
                    x={r.x}
                    y={r.y}
                    width={r.width}
                    height={r.height}
                    fill="rgba(239, 68, 68, 0.14)"
                    stroke="#dc2626"
                    strokeWidth={Math.max(2, Math.round(vbWidth / 380))}
                  />
                ))}
              </svg>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function EvidenceViewer({
  selectedEventId,
  onSelectEventId,
}: {
  selectedEventId: string | null;
  onSelectEventId: (eventId: string) => void;
}) {
  const [events, setEvents] = useState<ChangeEventRecord[]>([]);
  const [evidence, setEvidence] = useState<ChangeEvidenceRecord | null>(null);
  const [comparison, setComparison] = useState<EventComparisonResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [mainTab, setMainTab] = useState<"visual" | "structured">("visual");
  const [compareMode, setCompareMode] = useState<"side-by-side" | "overlay">("side-by-side");
  const [overlayOpacity, setOverlayOpacity] = useState(50);
  const [highlightBoxes, setHighlightBoxes] = useState(true);
  const [zoomModal, setZoomModal] = useState<{ src: string; title: string } | null>(null);
  const [zoomLevel, setZoomLevel] = useState(100);

  useEffect(() => {
    fetchEvents({ limit: 100 })
      .then((res) => {
        setEvents(res.events);
        if (!selectedEventId && res.events.length > 0) {
          onSelectEventId(res.events[0].event_id);
        }
      })
      .catch(() => setEvents([]));
  }, [selectedEventId, onSelectEventId]);

  const activeEvent = useMemo(
    () => events.find((e) => e.event_id === selectedEventId) ?? null,
    [events, selectedEventId]
  );

  useEffect(() => {
    if (!selectedEventId) {
      setEvidence(null);
      setComparison(null);
      return;
    }
    setLoading(true);
    setError(null);
    Promise.all([
      fetchEventEvidence(selectedEventId).catch((err) => {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }),
      fetchEventComparison(selectedEventId).catch(() => null),
    ])
      .then(([ev, comp]) => {
        setEvidence(ev);
        setComparison(comp);
        if (!ev && !comp) {
          setError("No screenshot evidence or snapshot comparison record found for this event.");
        }
      })
      .catch((err) => {
        setEvidence(null);
        setComparison(null);
        setError(err instanceof Error ? err.message : "Unable to load comparison data.");
      })
      .finally(() => setLoading(false));
  }, [selectedEventId]);

  const displayEvent = activeEvent ?? comparison?.event ?? null;
  const beforeUrl = evidence?.before_screenshot_path
    ? resolveEvidenceImageUrl(evidence.event_id, "before")
    : null;
  const afterUrl = evidence?.after_screenshot_path
    ? resolveEvidenceImageUrl(evidence.event_id, "after")
    : null;
  const diffUrl = evidence?.diff_screenshot_path
    ? resolveEvidenceImageUrl(evidence.event_id, "diff")
    : null;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Side-by-Side Change Comparison</h2>
          <p className="text-sm text-slate-500">
            Visual before/after/difference panels, overlay comparison, and HTML / structured data diffs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedEventId ?? ""}
            onChange={(e) => onSelectEventId(e.target.value)}
            className="max-w-xs rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
          >
            <option value="">Select a change event…</option>
            {events.map((ev) => (
              <option key={ev.event_id} value={ev.event_id}>
                [{ev.severity.toUpperCase()}] {ev.change_category} — {formatDateTime(ev.detected_at)}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => setHighlightBoxes((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-medium ${
              highlightBoxes
                ? "border-teal-500 bg-teal-50 text-teal-800"
                : "border-slate-200 bg-white text-slate-700"
            }`}
          >
            <Columns2 className="h-3.5 w-3.5" />
            {highlightBoxes ? "Bounding Boxes On" : "Bounding Boxes Off"}
          </button>
        </div>
      </div>

      {/* Event Context Header (Severity, Timestamp, Component/Section) */}
      {displayEvent && (
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <SeverityBadge severity={displayEvent.severity} />
              <EventStatusBadge status={displayEvent.status} />
              <span className="text-sm font-semibold text-slate-900">
                {displayEvent.change_category}
              </span>
            </div>
            <span className="text-xs text-slate-500">
              Detected {formatDateTime(displayEvent.detected_at)}
            </span>
          </div>
          <p className="mt-1.5 text-xs text-slate-600">{displayEvent.classification_reason}</p>
          <div className="mt-2 flex flex-wrap gap-4 text-[11px] text-slate-500">
            <span>
              Changed component / section:{" "}
              <strong className="font-mono text-slate-800">{displayEvent.changed_component}</strong>
            </span>
            {evidence && (
              <span>
                Visual change:{" "}
                <strong className="text-slate-800">
                  {evidence.difference_percentage !== null
                    ? `${evidence.difference_percentage.toFixed(2)}%`
                    : "—"}
                </strong>
              </span>
            )}
          </div>
        </div>
      )}

      {/* Visual Comparison vs HTML/Structured Data Comparison Tab Bar */}
      {(evidence || comparison) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 pb-2">
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setMainTab("visual")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-medium ${
                mainTab === "visual"
                  ? "bg-teal-600 text-white shadow-sm"
                  : "bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
              }`}
            >
              <ImageIcon className="h-3.5 w-3.5" />
              Visual Screenshot Comparison
            </button>
            <button
              type="button"
              onClick={() => setMainTab("structured")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-xs font-medium ${
                mainTab === "structured"
                  ? "bg-teal-600 text-white shadow-sm"
                  : "bg-white border border-slate-200 text-slate-700 hover:bg-slate-50"
              }`}
            >
              <FileCode2 className="h-3.5 w-3.5" />
              HTML / Structured Data Comparison
            </button>
          </div>

          {mainTab === "visual" && evidence && beforeUrl && afterUrl && (
            <div className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white p-1 text-xs">
              <button
                type="button"
                onClick={() => setCompareMode("side-by-side")}
                className={`rounded-md px-2.5 py-1 font-medium ${
                  compareMode === "side-by-side"
                    ? "bg-slate-900 text-white"
                    : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                Side-by-Side (3 Panels)
              </button>
              <button
                type="button"
                onClick={() => setCompareMode("overlay")}
                className={`rounded-md px-2.5 py-1 font-medium ${
                  compareMode === "overlay"
                    ? "bg-slate-900 text-white"
                    : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                Overlay Slider
              </button>
            </div>
          )}
        </div>
      )}

      {displayEvent && (displayEvent.evidence_status === "pending" || displayEvent.evidence_status === "none") && !evidence && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800">
          Evidence status for this event is <strong>{displayEvent.evidence_status}</strong>. Use the HTML / Structured Data Comparison tab above if screenshots are unavailable.
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-slate-200 bg-white px-4 py-4 text-xs text-slate-600">
          {error}
        </div>
      )}

      {loading && (
        <div className="flex items-center gap-2 py-8 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading comparison data…
        </div>
      )}

      {mainTab === "visual" && evidence && (
        <>
          {evidence.evidence_status === "partial_missing_before" && (
            <div className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
              <div>
                <p className="font-semibold">Before screenshot unavailable</p>
                <p className="mt-0.5">
                  {evidence.error_details ||
                    "No valid screenshot was available for the previous snapshot, so a before/diff image could not be generated."}
                </p>
              </div>
            </div>
          )}

          {evidence.evidence_status === "failed" && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
              Evidence capture failed: {evidence.error_details || "Unknown error"}
            </div>
          )}

          {/* Metadata Summary */}
          <div className="grid gap-3 sm:grid-cols-4">
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
              <span className="text-[11px] text-slate-500">Visual Difference</span>
              <p className="mt-1 text-lg font-semibold text-slate-900">
                {evidence.difference_percentage !== null ? `${evidence.difference_percentage.toFixed(2)}%` : "—"}
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
              <span className="text-[11px] text-slate-500">Changed Regions</span>
              <p className="mt-1 text-lg font-semibold text-slate-900">{evidence.changed_regions.length}</p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
              <span className="text-[11px] text-slate-500">Capture Mode</span>
              <p className="mt-1 text-sm font-semibold capitalize text-slate-900">
                {evidence.capture_mode.replace("_", " ")} ({evidence.viewport_width}×{evidence.viewport_height})
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
              <span className="text-[11px] text-slate-500">Evidence Status</span>
              <p className="mt-1 text-sm font-semibold text-slate-900">{evidence.evidence_status}</p>
            </div>
          </div>

          {compareMode === "side-by-side" || !beforeUrl || !afterUrl ? (
            <div className="grid gap-4 lg:grid-cols-3">
              <EvidenceImageCard
                title="Before Screenshot"
                src={beforeUrl}
                regions={evidence.changed_regions}
                showBoxes={highlightBoxes}
                width={evidence.viewport_width}
                height={evidence.viewport_height}
                unavailableMessage="Previous screenshot unavailable for this event."
                onZoom={(src, title) => {
                  setZoomLevel(100);
                  setZoomModal({ src, title });
                }}
              />
              <EvidenceImageCard
                title="After Screenshot"
                src={afterUrl}
                regions={evidence.changed_regions}
                showBoxes={highlightBoxes}
                width={evidence.viewport_width}
                height={evidence.viewport_height}
                unavailableMessage="After screenshot unavailable."
                onZoom={(src, title) => {
                  setZoomLevel(100);
                  setZoomModal({ src, title });
                }}
              />
              <EvidenceImageCard
                title="Visual Difference"
                src={diffUrl}
                width={evidence.viewport_width}
                height={evidence.viewport_height}
                unavailableMessage="Difference image requires both before and after screenshots."
                onZoom={(src, title) => {
                  setZoomLevel(100);
                  setZoomModal({ src, title });
                }}
              />
            </div>
          ) : (
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="text-xs font-semibold text-slate-800">
                  Interactive Before / After Overlay ({overlayOpacity}% After)
                </span>
                <div className="flex items-center gap-3 text-xs">
                  <span className="text-slate-500">Before (0%)</span>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    value={overlayOpacity}
                    onChange={(e) => setOverlayOpacity(Number(e.target.value))}
                    className="w-44 accent-teal-600"
                  />
                  <span className="text-slate-500">After (100%)</span>
                </div>
              </div>
              <div className="relative mx-auto max-h-[540px] overflow-auto rounded-lg border border-slate-200 bg-slate-100 p-2">
                <div className="relative mx-auto max-w-4xl">
                  <img src={beforeUrl} alt="Before Screenshot" className="block w-full rounded" />
                  <img
                    src={afterUrl}
                    alt="After Screenshot"
                    style={{ opacity: overlayOpacity / 100 }}
                    className="absolute inset-0 block h-full w-full rounded object-cover"
                  />
                </div>
              </div>
            </div>
          )}

          {/* Changed Regions Table */}
          {evidence.changed_regions.length > 0 && (
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
                Detected Changed Regions ({evidence.changed_regions.length})
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500">
                    <tr>
                      <th className="py-2 pr-3">#</th>
                      <th className="py-2 pr-3">Type</th>
                      <th className="py-2 pr-3">Bounding Box (x, y, w×h)</th>
                      <th className="py-2 pr-3">Area</th>
                      <th className="py-2">Change Ratio</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {evidence.changed_regions.map((r, i) => (
                      <tr key={i}>
                        <td className="py-2 pr-3 font-semibold text-slate-800">#{i + 1}</td>
                        <td className="py-2 pr-3 capitalize text-slate-700">{r.region_type}</td>
                        <td className="py-2 pr-3 font-mono text-slate-700">
                          {r.x}, {r.y}, {r.width}×{r.height}
                        </td>
                        <td className="py-2 pr-3 text-slate-600">{r.area} px²</td>
                        <td className="py-2 text-slate-600">{(r.change_ratio * 100).toFixed(1)}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {/* HTML / Structured Data Comparison Tab */}
      {mainTab === "structured" && comparison && (
        <div className="space-y-4">
          {/* Snapshot Versions & Hashes */}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm text-xs">
              <p className="font-semibold text-slate-900">
                Previous Snapshot v{comparison.previous_version_number}
              </p>
              <p className="mt-0.5 text-slate-500">{formatDateTime(comparison.previous_captured_at)}</p>
              <p className="mt-1 truncate font-mono text-[11px] text-slate-600">
                Hash: {comparison.previous_page_hash}
              </p>
              <p className="mt-1 text-slate-600">
                {comparison.previous_components.length} extracted component(s)
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm text-xs">
              <p className="font-semibold text-slate-900">
                Current Snapshot v{comparison.current_version_number}
              </p>
              <p className="mt-0.5 text-slate-500">{formatDateTime(comparison.current_captured_at)}</p>
              <p className="mt-1 truncate font-mono text-[11px] text-slate-600">
                Hash: {comparison.current_page_hash}
              </p>
              <p className="mt-1 text-slate-600">
                {comparison.current_components.length} extracted component(s)
              </p>
            </div>
          </div>

          {/* Price / Product & Structured Entity Changes */}
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
              Price, Product &amp; Structured Entity Changes ({comparison.entity_changes.length})
            </h3>
            {comparison.entity_changes.length === 0 ? (
              <p className="text-xs text-slate-500">No structured entity or price differences detected.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500">
                    <tr>
                      <th className="py-2 pr-3">Entity</th>
                      <th className="py-2 pr-3">Change Field</th>
                      <th className="py-2 pr-3">Kind</th>
                      <th className="py-2 pr-3">Before</th>
                      <th className="py-2">After</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {comparison.entity_changes.map((ch, idx) => (
                      <tr key={idx}>
                        <td className="py-2 pr-3 font-medium text-slate-900">
                          {String(ch.entity_key ?? ch.entity_type ?? "entity")}
                        </td>
                        <td className="py-2 pr-3 font-mono text-[11px] text-slate-600">
                          {String(ch.change_field ?? "value")}
                        </td>
                        <td className="py-2 pr-3 capitalize text-slate-600">
                          {String(ch.change_kind ?? "modified")}
                        </td>
                        <td className="max-w-[220px] truncate py-2 pr-3 font-mono text-[11px] text-rose-700">
                          {JSON.stringify(ch.before)}
                        </td>
                        <td className="max-w-[220px] truncate py-2 font-mono text-[11px] text-emerald-700">
                          {JSON.stringify(ch.after)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Added / Removed / Modified Elements & Sections */}
          <div className="grid gap-4 sm:grid-cols-3 text-xs">
            <div className="rounded-xl border border-emerald-200 bg-white p-4 shadow-sm">
              <p className="font-semibold text-emerald-800">
                Added Elements &amp; Sections ({comparison.added_elements.length + comparison.added_sections.length})
              </p>
              <div className="mt-2 max-h-48 space-y-1 overflow-y-auto font-mono text-[11px] text-emerald-900">
                {comparison.added_sections.map((s) => (
                  <p key={s}>+ [section] {s}</p>
                ))}
                {comparison.added_elements.map((el, i) => (
                  <p key={i}>+ {String(el.element_id ?? el.selector ?? JSON.stringify(el))}</p>
                ))}
                {comparison.added_sections.length === 0 && comparison.added_elements.length === 0 && (
                  <p className="font-sans text-slate-400">None</p>
                )}
              </div>
            </div>

            <div className="rounded-xl border border-rose-200 bg-white p-4 shadow-sm">
              <p className="font-semibold text-rose-800">
                Removed Elements &amp; Sections ({comparison.removed_elements.length + comparison.removed_sections.length})
              </p>
              <div className="mt-2 max-h-48 space-y-1 overflow-y-auto font-mono text-[11px] text-rose-900">
                {comparison.removed_sections.map((s) => (
                  <p key={s}>- [section] {s}</p>
                ))}
                {comparison.removed_elements.map((el, i) => (
                  <p key={i}>- {String(el.element_id ?? el.selector ?? JSON.stringify(el))}</p>
                ))}
                {comparison.removed_sections.length === 0 && comparison.removed_elements.length === 0 && (
                  <p className="font-sans text-slate-400">None</p>
                )}
              </div>
            </div>

            <div className="rounded-xl border border-amber-200 bg-white p-4 shadow-sm">
              <p className="font-semibold text-amber-800">
                Modified Elements &amp; Sections ({comparison.modified_elements.length + comparison.changed_sections.length})
              </p>
              <div className="mt-2 max-h-48 space-y-1 overflow-y-auto font-mono text-[11px] text-amber-900">
                {comparison.changed_sections.map((s) => (
                  <p key={s}>~ [section] {s}</p>
                ))}
                {comparison.modified_elements.map((el, i) => (
                  <p key={i}>~ {String(el.element_id ?? el.selector ?? JSON.stringify(el))}</p>
                ))}
                {comparison.changed_sections.length === 0 && comparison.modified_elements.length === 0 && (
                  <p className="font-sans text-slate-400">None</p>
                )}
              </div>
            </div>
          </div>

          {/* Layout Changes Summary */}
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold uppercase tracking-wide text-slate-500">
                Layout Changes
              </h3>
              <span className="text-slate-600">
                Major structural shift:{" "}
                <strong>{comparison.layout_diff.major_structural_change ? "Yes" : "No"}</strong> ·{" "}
                Position shifts: {(comparison.layout_diff.position_changes ?? []).length} · Size changes:{" "}
                {(comparison.layout_diff.size_changes ?? []).length} · Visibility:{" "}
                {(comparison.layout_diff.visibility_changes ?? []).length}
              </span>
            </div>
          </div>

          {/* Normalized HTML / DOM Line Diff & Before/After Views */}
          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              HTML / Normalized DOM Diff
            </h3>
            {comparison.unified_dom_diff.length === 0 ? (
              <p className="text-xs text-slate-500">No text line diff in normalized DOM.</p>
            ) : (
              <pre className="max-h-72 overflow-auto rounded-lg border border-slate-200 bg-slate-50 p-3 text-[11px] leading-relaxed">
                {comparison.unified_dom_diff.map((line, idx) => (
                  <div
                    key={idx}
                    className={
                      line.startsWith("+") && !line.startsWith("+++")
                        ? "bg-emerald-50 text-emerald-900"
                        : line.startsWith("-") && !line.startsWith("---")
                          ? "bg-rose-50 text-rose-900"
                          : "text-slate-700"
                    }
                  >
                    {line}
                  </div>
                ))}
              </pre>
            )}
          </div>
        </div>
      )}

      {/* Full-size Preview & Zoom Lightbox */}
      {zoomModal && (
        <div
          className="fixed inset-0 z-50 flex flex-col bg-slate-900/80 p-4 backdrop-blur-sm"
          onClick={() => setZoomModal(null)}
        >
          <div
            className="mx-auto flex w-full max-w-6xl items-center justify-between rounded-t-xl border border-slate-200 bg-white px-4 py-3"
            onClick={(e) => e.stopPropagation()}
          >
            <span className="text-sm font-semibold text-slate-900">{zoomModal.title}</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setZoomLevel((z) => Math.max(50, z - 25))}
                className="rounded border border-slate-200 p-1.5 text-slate-700 hover:bg-slate-50"
                title="Zoom out"
              >
                <ZoomOut className="h-4 w-4" />
              </button>
              <span className="w-12 text-center text-xs font-medium text-slate-700">{zoomLevel}%</span>
              <button
                type="button"
                onClick={() => setZoomLevel((z) => Math.min(300, z + 25))}
                className="rounded border border-slate-200 p-1.5 text-slate-700 hover:bg-slate-50"
                title="Zoom in"
              >
                <ZoomIn className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={() => setZoomModal(null)}
                className="rounded border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>
          <div
            className="mx-auto flex-1 w-full max-w-6xl overflow-auto rounded-b-xl border-x border-b border-slate-200 bg-slate-100 p-4"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={zoomModal.src}
              alt={zoomModal.title}
              style={{ width: `${zoomLevel}%` }}
              className="mx-auto rounded border border-slate-300 bg-white shadow"
            />
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 6. Snapshot and Extraction Explorer
// ---------------------------------------------------------------------------

export function SnapshotExplorer({
  selectedPageId,
  onSelectPageId,
  onOpenEventEvidence,
  onPagesChanged,
}: {
  selectedPageId: string | null;
  onSelectPageId: (pageId: string) => void;
  onOpenEventEvidence?: (eventId: string) => void;
  onPagesChanged?: () => Promise<void> | void;
}) {
  const [pages, setPages] = useState<PageOverviewRecord[]>([]);
  const [snapshots, setSnapshots] = useState<PageSnapshotSummary[]>([]);
  const [pageEvents, setPageEvents] = useState<ChangeEventRecord[]>([]);
  const [selectedSnapshotId, setSelectedSnapshotId] = useState<string | null>(null);
  const [componentsData, setComponentsData] = useState<PageComponentsResponse | null>(null);
  const [hashesData, setHashesData] = useState<PageHashesResponse | null>(null);
  const [activeEntityBucket, setActiveEntityBucket] = useState<string>("products");
  const [explorerTab, setExplorerTab] = useState<
    "screenshot" | "components" | "entities" | "layout" | "hashes" | "changes"
  >("components");
  const [loading, setLoading] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [captureNote, setCaptureNote] = useState<string | null>(null);
  const [shotFailed, setShotFailed] = useState(false);
  const [shotZoomOpen, setShotZoomOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadPagesList = useCallback(() => {
    fetchPagesOverview({ discovery_status: "discovered", limit: 200, offset: 0 })
      .then((res) => {
        setPages(res.pages);
        if (!selectedPageId && res.pages.length > 0) {
          onSelectPageId(res.pages[0].page_id);
        }
      })
      .catch(() => setPages([]));
  }, [selectedPageId, onSelectPageId]);

  useEffect(() => {
    loadPagesList();
  }, [loadPagesList]);

  const loadPageArtifacts = useCallback((pageId: string) => {
    setLoading(true);
    setError(null);
    Promise.all([
      fetchPageSnapshots(pageId, 50),
      fetchPageEvents(pageId, 50, 0).catch(() => ({ total: 0, events: [] })),
    ])
      .then(([snapRes, evRes]) => {
        setSnapshots(snapRes.snapshots);
        setSelectedSnapshotId(snapRes.snapshots[0]?.snapshot_id ?? null);
        setPageEvents(evRes.events);
      })
      .catch((err) => {
        setSnapshots([]);
        setSelectedSnapshotId(null);
        setPageEvents([]);
        setError(err instanceof Error ? err.message : "Failed to load snapshots.");
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    setSelectedSnapshotId(null);
    setComponentsData(null);
    setHashesData(null);
    if (!selectedPageId) {
      setSnapshots([]);
      setPageEvents([]);
      return;
    }
    loadPageArtifacts(selectedPageId);
  }, [selectedPageId, loadPageArtifacts]);

  useEffect(() => {
    setShotFailed(false);
    const snapBelongsToPage = snapshots.some(
      (s) => s.snapshot_id === selectedSnapshotId && s.page_id === selectedPageId
    );
    if (!selectedPageId || !selectedSnapshotId || !snapBelongsToPage) {
      setComponentsData(null);
      setHashesData(null);
      return;
    }
    setLoading(true);
    Promise.all([
      fetchPageComponents(selectedPageId, selectedSnapshotId),
      fetchPageHashes(selectedPageId, selectedSnapshotId),
    ])
      .then(([compRes, hashRes]) => {
        setComponentsData(compRes);
        setHashesData(hashRes);
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : "Failed to inspect snapshot.");
      })
      .finally(() => setLoading(false));
  }, [selectedPageId, selectedSnapshotId]);

  const selectedPageRecord = useMemo(
    () => pages.find((p) => p.page_id === selectedPageId) ?? null,
    [pages, selectedPageId]
  );

  const selectedSnapshotRecord = useMemo(
    () => snapshots.find((s) => s.snapshot_id === selectedSnapshotId) ?? null,
    [snapshots, selectedSnapshotId]
  );

  const entityBuckets = useMemo(
    () => Object.keys(componentsData?.entities ?? {}),
    [componentsData]
  );

  const handleManualCapture = async () => {
    if (!selectedPageId) return;
    setCapturing(true);
    setCaptureNote(null);
    setError(null);
    try {
      const res = await capturePageSnapshot(selectedPageId);
      setCaptureNote(
        `Capture status '${res.capture_status}' (${res.captured_at ? formatDateTime(res.captured_at) : ""})${
          res.meaningful_changes_detected ? " — Change event detected." : ""
        }`
      );
      loadPageArtifacts(selectedPageId);
      loadPagesList();
      if (onPagesChanged) await onPagesChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to capture snapshot.");
    } finally {
      setCapturing(false);
    }
  };

  const screenshotUrl = selectedSnapshotId
    ? resolveSnapshotScreenshotUrl(selectedSnapshotId)
    : null;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Page View &amp; Snapshot Explorer</h2>
          <p className="text-sm text-slate-500">
            Inspect discovered page metadata, current screenshot, extracted components, entities, snapshot history, and detected changes.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedPageId ?? ""}
            onChange={(e) => onSelectPageId(e.target.value)}
            className="max-w-md rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
          >
            <option value="">Select a discovered page…</option>
            {pages.map((p) => (
              <option key={p.page_id} value={p.page_id}>
                {p.site_name} — {p.title || p.url} ({p.snapshot_count} snapshots)
              </option>
            ))}
          </select>

          {selectedPageId && (
            <>
              <button
                type="button"
                disabled={capturing}
                onClick={() => void handleManualCapture()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-3 py-2 text-xs font-medium text-white shadow-sm hover:bg-teal-500 disabled:opacity-60"
              >
                {capturing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Camera className="h-3.5 w-3.5" />}
                {capturing ? "Capturing…" : "Capture Snapshot"}
              </button>
              <button
                type="button"
                onClick={() => {
                  setDeleteErr(null);
                  setDeleteOpen(true);
                }}
                className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-700 hover:bg-rose-100"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Delete Page
              </button>
            </>
          )}
        </div>
      </div>

      {/* Selected Page Summary Metadata */}
      {selectedPageRecord && (
        <div className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:grid-cols-4 text-xs">
          <div className="sm:col-span-2 min-w-0">
            <span className="text-[11px] text-slate-500">Page Title &amp; URL</span>
            <p className="mt-0.5 truncate font-semibold text-slate-900">
              {selectedPageRecord.title || "(Untitled Page)"}
            </p>
            <p className="truncate text-[11px] text-slate-500">{selectedPageRecord.url}</p>
          </div>
          <div>
            <span className="text-[11px] text-slate-500">Latest Snapshot Date</span>
            <p className="mt-0.5 font-medium text-slate-900">
              {formatDateTime(snapshots[0]?.captured_at ?? selectedPageRecord.last_checked_at)}
            </p>
          </div>
          <div>
            <span className="text-[11px] text-slate-500">Snapshot &amp; Event Counts</span>
            <p className="mt-0.5 font-medium text-slate-900">
              {snapshots.length} snapshot(s) · {pageEvents.length} change event(s)
            </p>
          </div>
        </div>
      )}

      {captureNote && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-900">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
          <span>{captureNote}</span>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          {error}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Snapshot History Column */}
        <div className="lg:col-span-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            Snapshot History ({snapshots.length})
          </h3>
          {snapshots.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-500">
              {loading ? "Loading snapshots…" : "No snapshots captured for this page yet. Run a monitoring check first."}
            </p>
          ) : (
            <div className="max-h-[520px] space-y-2 overflow-y-auto">
              {snapshots.map((snap) => {
                const isSelected = snap.snapshot_id === selectedSnapshotId;
                return (
                  <button
                    key={snap.snapshot_id}
                    type="button"
                    onClick={() => setSelectedSnapshotId(snap.snapshot_id)}
                    className={`w-full rounded-lg border p-3 text-left transition ${
                      isSelected
                        ? "border-teal-500 bg-teal-50/60"
                        : "border-slate-200 bg-white hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-900">
                        Snapshot v{snap.version_number}
                        {snap.is_baseline ? " (Baseline)" : ""}
                      </span>
                      <span className="text-[11px] text-slate-500">
                        {snap.component_count} comp · {snap.layout_count} layout
                      </span>
                    </div>
                    <p className="mt-1 font-mono text-[11px] text-slate-500" title={snap.page_hash}>
                      Hash: {shortHash(snap.page_hash, 20)}
                    </p>
                    <p className="mt-1 text-[11px] text-slate-400">{formatDateTime(snap.captured_at)}</p>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Snapshot Details Column */}
        <div className="lg:col-span-8">
          {!componentsData || !hashesData ? (
            <div className="rounded-xl border border-slate-200 bg-white p-10 text-center text-xs text-slate-500">
              {loading ? "Loading snapshot details…" : "Select a snapshot from history to inspect its structure and hashes."}
            </div>
          ) : (
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
              {/* Top Hash Summary */}
              <div className="grid gap-3 sm:grid-cols-3 text-xs">
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                  <span className="text-[11px] text-slate-500">Page Merkle Hash</span>
                  <p className="mt-1 truncate font-mono text-slate-900" title={hashesData.page_hash}>
                    {hashesData.page_hash}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                  <span className="text-[11px] text-slate-500">DOM Content Hash</span>
                  <p className="mt-1 truncate font-mono text-slate-900" title={hashesData.dom_content_hash}>
                    {hashesData.dom_content_hash}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                  <span className="text-[11px] text-slate-500">DOM Structure Hash</span>
                  <p className="mt-1 truncate font-mono text-slate-900" title={hashesData.dom_structure_hash}>
                    {hashesData.dom_structure_hash}
                  </p>
                </div>
              </div>

              {/* Sub-tabs */}
              <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
                {(
                  [
                    { id: "components", label: `Components (${componentsData.components.length})` },
                    { id: "entities", label: "Structured Entities" },
                    { id: "screenshot", label: "Current Screenshot" },
                    { id: "changes", label: `Detected Changes (${pageEvents.length})` },
                    { id: "layout", label: `Layout (${componentsData.layout.length})` },
                    { id: "hashes", label: `Hashes (${hashesData.element_hashes.length})` },
                  ] as const
                ).map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setExplorerTab(t.id)}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                      explorerTab === t.id
                        ? "bg-teal-600 text-white"
                        : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>

              {explorerTab === "screenshot" && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between text-xs text-slate-600">
                    <span>
                      Snapshot v{selectedSnapshotRecord?.version_number ?? "—"} screenshot (
                      {selectedSnapshotRecord?.captured_at
                        ? formatDateTime(selectedSnapshotRecord.captured_at)
                        : "—"}
                      )
                    </span>
                    {screenshotUrl && !shotFailed && (
                      <button
                        type="button"
                        onClick={() => setShotZoomOpen(true)}
                        className="inline-flex items-center gap-1 rounded border border-slate-200 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
                      >
                        <Maximize2 className="h-3.5 w-3.5" />
                        Full-Size Preview
                      </button>
                    )}
                  </div>
                  {!screenshotUrl || shotFailed ? (
                    <div className="flex h-64 flex-col items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 text-xs text-slate-500">
                      <ImageIcon className="mb-2 h-6 w-6 text-slate-400" />
                      <span>No stored screenshot available for this snapshot version.</span>
                    </div>
                  ) : (
                    <div
                      onClick={() => setShotZoomOpen(true)}
                      className="max-h-96 cursor-zoom-in overflow-auto rounded-lg border border-slate-200 bg-slate-100 p-2"
                    >
                      <img
                        src={screenshotUrl}
                        alt={`Snapshot v${selectedSnapshotRecord?.version_number ?? ""}`}
                        onError={() => setShotFailed(true)}
                        className="mx-auto block w-full rounded"
                      />
                    </div>
                  )}
                </div>
              )}

              {explorerTab === "changes" && (
                pageEvents.length === 0 ? (
                  <p className="py-4 text-xs text-slate-500">
                    No change events detected yet for this page.
                  </p>
                ) : (
                  <div className="max-h-96 space-y-2 overflow-y-auto">
                    {pageEvents.map((ev) => (
                      <div
                        key={ev.event_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex items-center gap-2">
                            <SeverityBadge severity={ev.severity} />
                            <EventStatusBadge status={ev.status} />
                            <span className="font-semibold text-slate-900">{ev.change_category}</span>
                          </div>
                          <p className="text-slate-600">{ev.classification_reason}</p>
                          <p className="text-[11px] text-slate-400">
                            Component: {ev.changed_component} · {formatDateTime(ev.detected_at)}
                          </p>
                        </div>
                        {onOpenEventEvidence && (
                          <button
                            type="button"
                            onClick={() => onOpenEventEvidence(ev.event_id)}
                            className="inline-flex items-center gap-1 rounded-md border border-teal-200 bg-teal-50 px-2.5 py-1 text-xs font-medium text-teal-800 hover:bg-teal-100"
                          >
                            <Eye className="h-3.5 w-3.5" />
                            Compare Change
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )
              )}

              {explorerTab === "components" && (
                <div className="max-h-96 overflow-y-auto rounded-lg border border-slate-200">
                  <table className="w-full text-left text-xs">
                    <thead className="sticky top-0 bg-slate-50 text-slate-600">
                      <tr className="border-b border-slate-200">
                        <th className="px-3 py-2 font-medium">Component ID</th>
                        <th className="px-3 py-2 font-medium">Type</th>
                        <th className="px-3 py-2 font-medium">Selector Hint</th>
                        <th className="px-3 py-2 font-medium">Entities</th>
                        <th className="px-3 py-2 font-medium">Section Hash</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {componentsData.components.map((c) => (
                        <tr key={c.component_id}>
                          <td className="px-3 py-2 font-mono text-[11px] font-medium text-slate-900">
                            {c.component_id}
                          </td>
                          <td className="px-3 py-2 capitalize text-slate-700">{c.component_type}</td>
                          <td className="px-3 py-2 font-mono text-[11px] text-slate-500">{c.selector_hint}</td>
                          <td className="px-3 py-2 text-slate-700">{c.entity_count}</td>
                          <td className="px-3 py-2 font-mono text-[11px] text-slate-500">
                            {shortHash(hashesData.section_hashes[c.component_id], 14)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {explorerTab === "entities" && (
                <div className="space-y-3">
                  <div className="flex flex-wrap gap-1.5">
                    {entityBuckets.map((b) => (
                      <button
                        key={b}
                        type="button"
                        onClick={() => setActiveEntityBucket(b)}
                        className={`rounded-md border px-2.5 py-1 text-xs font-medium capitalize ${
                          activeEntityBucket === b
                            ? "border-sky-500 bg-sky-50 text-sky-800"
                            : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                        }`}
                      >
                        {b} ({componentsData.entities[b]?.length ?? 0})
                      </button>
                    ))}
                  </div>
                  <div className="max-h-80 overflow-auto rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <pre className="text-[11px] text-slate-800">
                      {JSON.stringify(componentsData.entities[activeEntityBucket] ?? [], null, 2)}
                    </pre>
                  </div>
                </div>
              )}

              {explorerTab === "layout" && (
                <div className="max-h-96 overflow-y-auto rounded-lg border border-slate-200">
                  <table className="w-full text-left text-xs">
                    <thead className="sticky top-0 bg-slate-50 text-slate-600">
                      <tr className="border-b border-slate-200">
                        <th className="px-3 py-2 font-medium">Selector</th>
                        <th className="px-3 py-2 font-medium">Type</th>
                        <th className="px-3 py-2 font-medium">Position (x, y)</th>
                        <th className="px-3 py-2 font-medium">Size (w×h)</th>
                        <th className="px-3 py-2 font-medium">Visible</th>
                        <th className="px-3 py-2 font-medium">Parent Component</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {componentsData.layout.map((l, idx) => (
                        <tr key={idx}>
                          <td className="max-w-[180px] truncate px-3 py-2 font-mono text-[11px] text-slate-800">
                            {l.selector}
                          </td>
                          <td className="px-3 py-2 text-slate-600">{l.element_type}</td>
                          <td className="px-3 py-2 font-mono text-slate-700">
                            {l.x}, {l.y}
                          </td>
                          <td className="px-3 py-2 font-mono text-slate-700">
                            {l.width}×{l.height}
                          </td>
                          <td className="px-3 py-2">
                            <span className={l.visible ? "text-emerald-700" : "text-slate-400"}>
                              {l.visible ? "Visible" : "Hidden"}
                            </span>
                          </td>
                          <td className="px-3 py-2 font-mono text-[11px] text-slate-500">
                            {l.parent_component}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {explorerTab === "hashes" && (
                <div className="space-y-4">
                  <div>
                    <h4 className="mb-1.5 text-xs font-semibold text-slate-700">
                      Section / Component Hashes ({Object.keys(hashesData.section_hashes).length})
                    </h4>
                    <div className="max-h-44 overflow-y-auto rounded-lg border border-slate-200">
                      <table className="w-full text-left text-xs">
                        <tbody className="divide-y divide-slate-100">
                          {Object.entries(hashesData.section_hashes).map(([cid, hash]) => (
                            <tr key={cid}>
                              <td className="px-3 py-1.5 font-mono text-[11px] font-medium text-slate-800">{cid}</td>
                              <td className="px-3 py-1.5 font-mono text-[11px] text-slate-500">{hash}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                  <div>
                    <h4 className="mb-1.5 text-xs font-semibold text-slate-700">
                      Element Hashes ({hashesData.element_hashes.length})
                    </h4>
                    <div className="max-h-56 overflow-y-auto rounded-lg border border-slate-200">
                      <table className="w-full text-left text-xs">
                        <thead className="sticky top-0 bg-slate-50 text-slate-600">
                          <tr className="border-b border-slate-200">
                            <th className="px-3 py-1.5 font-medium">Element</th>
                            <th className="px-3 py-1.5 font-medium">Component</th>
                            <th className="px-3 py-1.5 font-medium">Type</th>
                            <th className="px-3 py-1.5 font-medium">SHA-256</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {hashesData.element_hashes.map((eh) => (
                            <tr key={eh.element_id}>
                              <td className="px-3 py-1.5 font-mono text-[11px] text-slate-800">{eh.element_id}</td>
                              <td className="px-3 py-1.5 font-mono text-[11px] text-slate-600">{eh.component_id}</td>
                              <td className="px-3 py-1.5 text-slate-600">{eh.element_type}</td>
                              <td className="px-3 py-1.5 font-mono text-[11px] text-slate-500">
                                {shortHash(eh.hash, 18)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {shotZoomOpen && screenshotUrl && (
        <div
          className="fixed inset-0 z-50 flex flex-col bg-slate-900/80 p-4 backdrop-blur-sm"
          onClick={() => setShotZoomOpen(false)}
        >
          <div
            className="mx-auto flex w-full max-w-6xl items-center justify-between rounded-t-xl border border-slate-200 bg-white px-4 py-3"
            onClick={(e) => e.stopPropagation()}
          >
            <span className="text-sm font-semibold text-slate-900">
              {selectedPageRecord?.title || selectedPageRecord?.url} — Snapshot v
              {selectedSnapshotRecord?.version_number ?? ""}
            </span>
            <button
              type="button"
              onClick={() => setShotZoomOpen(false)}
              className="rounded border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
          <div
            className="mx-auto flex-1 w-full max-w-6xl overflow-auto rounded-b-xl border-x border-b border-slate-200 bg-slate-100 p-4"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={screenshotUrl}
              alt="Full-size page snapshot"
              className="mx-auto max-w-full rounded border border-slate-300 bg-white shadow"
            />
          </div>
        </div>
      )}

      <DeleteConfirmModal
        open={deleteOpen && selectedPageRecord !== null}
        title="Delete Discovered Page"
        subjectLabel={
          selectedPageRecord
            ? `${selectedPageRecord.title || "(Untitled)"} — ${selectedPageRecord.url}`
            : ""
        }
        consequences={[
          "Discovered page record and monitoring target schedule",
          "All DOM snapshots captured for this page",
          "All change events and before/after/diff screenshot evidence",
        ]}
        confirmLabel="Delete Page"
        loading={deleting}
        error={deleteErr}
        onClose={() => setDeleteOpen(false)}
        onConfirm={async () => {
          if (!selectedPageRecord) return;
          setDeleting(true);
          setDeleteErr(null);
          try {
            await deleteDiscoveredPage(selectedPageRecord.page_id);
            setDeleteOpen(false);
            onSelectPageId("");
            loadPagesList();
            if (onPagesChanged) await onPagesChanged();
          } catch (err) {
            setDeleteErr(err instanceof Error ? err.message : "Failed to delete page.");
          } finally {
            setDeleting(false);
          }
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// 7. System Status & Settings (includes Phase 1 On-Demand Capture Utility)
// ---------------------------------------------------------------------------

export function SystemStatusSettings({
  health,
  monitorHealth,
  summary,
  onRefreshSystem,
  onOpenClearModal,
}: {
  health: HealthResponse | null;
  monitorHealth: MonitorHealthResponse | null;
  summary: DashboardSummary | null;
  onRefreshSystem: () => Promise<void> | void;
  onOpenClearModal: () => void;
}) {
  const [captureUrl, setCaptureUrl] = useState("");
  const [capturing, setCapturing] = useState(false);
  const [executions, setExecutions] = useState<ExecutionRecord[]>([]);
  const [selectedShots, setSelectedShots] = useState<ScreenshotItem[]>([]);
  const [selectedExec, setSelectedExec] = useState<ExecutionRecord | null>(null);
  const [captureMsg, setCaptureMsg] = useState<string | null>(null);
  const [captureOptions, setCaptureOptions] = useState<CaptureOptionsPayload>({
    enable_long_scroll: true,
    enable_load_more: false,
    enable_pagination: false,
    max_scroll_steps: 50,
    max_load_more_clicks: 5,
    max_pagination_pages: 3,
    crawl_site: false,
    max_crawl_pages: 10,
  });

  const loadExecs = useCallback(async () => {
    try {
      const list = await fetchExecutions(20);
      setExecutions(list);
    } catch {
      setExecutions([]);
    }
  }, []);

  useEffect(() => {
    void loadExecs();
  }, [loadExecs]);

  const handleCapture = async (e: FormEvent) => {
    e.preventDefault();
    if (!captureUrl.trim()) return;
    setCapturing(true);
    setCaptureMsg(null);
    try {
      const rec = await captureWebsiteUrl(captureUrl.trim(), captureOptions);
      await loadExecs();
      setSelectedExec(rec);
      const shots = await fetchExecutionScreenshots(rec.execution_id);
      setSelectedShots(shots.screenshots);
      setCaptureMsg(`Capture ${rec.status} for ${rec.website_url}`);
    } catch (err) {
      setCaptureMsg(err instanceof Error ? err.message : "Capture failed.");
    } finally {
      setCapturing(false);
    }
  };

  const backendReachable = Boolean(health?.database_connected && monitorHealth?.database_connected);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">System Status &amp; Settings</h2>
          <p className="text-sm text-slate-500">
            Backend API health, scheduler status, SQLite connectivity, recent errors, and manual screenshot capture.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void onRefreshSystem()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Check Status
        </button>
      </div>

      {/* System Status Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Backend API</span>
            <Server className={`h-4 w-4 ${backendReachable ? "text-emerald-600" : "text-rose-600"}`} />
          </div>
          <p className={`mt-2 text-base font-semibold ${backendReachable ? "text-emerald-700" : "text-rose-700"}`}>
            {backendReachable ? "Connected & Healthy" : "Unreachable / Degraded"}
          </p>
          <p className="mt-1 text-xs text-slate-500">FastAPI unified service</p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">SQLite Databases</span>
            <Database className="h-4 w-4 text-teal-600" />
          </div>
          <p className="mt-2 text-base font-semibold text-slate-900">
            {health?.database_connected && monitorHealth?.database_connected
              ? "Both Connected"
              : "Disconnected"}
          </p>
          <p className="mt-1 text-xs text-slate-500">Capture &amp; Monitoring stores</p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Monitoring Scheduler</span>
            <Activity className="h-4 w-4 text-sky-600" />
          </div>
          <p className="mt-2 text-base font-semibold text-slate-900">
            {monitorHealth?.scheduler.running ? "Running" : "Stopped / Unavailable"}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Poll interval: {monitorHealth ? `${monitorHealth.scheduler.poll_interval_seconds}s` : "—"}
          </p>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-slate-500">Active Targets</span>
            <CheckCircle2 className="h-4 w-4 text-emerald-600" />
          </div>
          <p className="mt-2 text-base font-semibold text-slate-900">
            {summary?.active_targets ?? 0} / {summary?.total_targets ?? 0}
          </p>
          <p className="mt-1 text-xs text-slate-500">Enabled monitoring targets</p>
        </div>
      </div>

      {/* Recent Monitoring Errors */}
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h3 className="mb-3 text-sm font-semibold text-slate-900">
          Recent Monitoring Errors ({summary?.recent_errors.length ?? 0})
        </h3>
        {!summary || summary.recent_errors.length === 0 ? (
          <p className="text-xs text-slate-500">No recent monitoring errors or blocked checks.</p>
        ) : (
          <div className="space-y-2">
            {summary.recent_errors.map((errChk) => (
              <div key={errChk.check_id} className="rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-rose-900">{errChk.url}</span>
                  <span className="text-rose-700">
                    {errChk.status} · {formatDateTime(errChk.checked_at)}
                  </span>
                </div>
                {errChk.error_details && (
                  <p className="mt-1 line-clamp-2 font-mono text-[11px] text-rose-800">
                    {errChk.error_details}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Database Management */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">Monitoring Database Management</h3>
          <p className="mt-1 text-xs text-slate-500">
            Clear all monitoring data or reset one selected website (discovered pages, snapshots, events, and evidence files) while leaving the capture database (executions.db) untouched.
          </p>
        </div>
        <button
          type="button"
          onClick={onOpenClearModal}
          className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-4 py-2 text-xs font-medium text-rose-700 hover:bg-rose-100"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Clear Database
        </button>
      </div>

      {/* Phase 1 On-Demand Screenshot Capture Utility */}
      <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-slate-900">On-Demand Screenshot Capture</h3>
            <p className="text-xs text-slate-500">
              Capture viewport and full-page screenshots for any public HTTP/HTTPS URL.
            </p>
          </div>
          {executions.length > 0 && (
            <button
              type="button"
              onClick={async () => {
                await clearAllExecutions();
                setSelectedExec(null);
                setSelectedShots([]);
                await loadExecs();
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Clear History
            </button>
          )}
        </div>

        <form onSubmit={handleCapture} className="flex flex-wrap gap-2">
          <input
            type="url"
            required
            value={captureUrl}
            onChange={(e) => setCaptureUrl(e.target.value)}
            placeholder="https://example.com/"
            className="min-w-[240px] flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
          />
          <label className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={captureOptions.enable_long_scroll}
              onChange={(e) =>
                setCaptureOptions((o) => ({ ...o, enable_long_scroll: e.target.checked }))
              }
            />
            Long Scroll
          </label>
          <button
            type="submit"
            disabled={capturing}
            className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-4 py-2 text-xs font-medium text-white hover:bg-teal-500 disabled:opacity-60"
          >
            {capturing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Camera className="h-3.5 w-3.5" />}
            Capture
          </button>
        </form>

        {captureMsg && <p className="text-xs text-slate-600">{captureMsg}</p>}

        {executions.length > 0 && (
          <div className="max-h-56 overflow-y-auto rounded-lg border border-slate-200">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr className="border-b border-slate-200">
                  <th className="px-3 py-2 font-medium">Website</th>
                  <th className="px-3 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium">Timestamp</th>
                  <th className="px-3 py-2 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {executions.map((rec) => (
                  <tr key={rec.execution_id}>
                    <td className="max-w-[260px] truncate px-3 py-2 text-slate-800">{rec.website_url}</td>
                    <td className="px-3 py-2 text-slate-600">{rec.status}</td>
                    <td className="px-3 py-2 text-slate-500">{formatDateTime(rec.execution_timestamp)}</td>
                    <td className="px-3 py-2 text-right space-x-2">
                      <button
                        type="button"
                        onClick={async () => {
                          setSelectedExec(rec);
                          const res = await fetchExecutionScreenshots(rec.execution_id);
                          setSelectedShots(res.screenshots);
                        }}
                        className="text-teal-700 hover:underline"
                      >
                        View
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          await deleteExecution(rec.execution_id);
                          await loadExecs();
                        }}
                        className="text-rose-600 hover:underline"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {selectedExec && selectedShots.length > 0 && (
          <div className="grid gap-3 sm:grid-cols-2">
            {selectedShots.slice(0, 4).map((shot) => (
              <div key={shot.filename} className="rounded-lg border border-slate-200 p-2.5">
                <div className="mb-1.5 flex items-center justify-between text-xs">
                  <span className="font-medium text-slate-800">{shot.kind}</span>
                  <a href={resolveApiUrl(shot.download_url)} className="text-teal-700 hover:underline">
                    Download
                  </a>
                </div>
                <img
                  src={resolveApiUrl(shot.url)}
                  alt={shot.filename}
                  className="max-h-56 w-full rounded border border-slate-200 object-contain"
                />
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
