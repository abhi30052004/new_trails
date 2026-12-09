import { FormEvent, MouseEvent as ReactMouseEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Columns2,
  FileCode2,
  Globe,
  History,
  Image as ImageIcon,
  Layers,
  ListChecks,
  Loader2,
  Maximize2,
  Move,
  Play,
  Search,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  fetchEventComparison,
  fetchEventEvidence,
  fetchPageSnapshots,
  isAbortError,
  resolveMonitorAssetUrl,
  resolveSnapshotScreenshotUrl,
} from "../api";
import type {
  ChangeEvidenceRecord,
  ChangedRegion,
  EventComparisonResponse,
  MonitoringScope,
  PageCategory,
  PageMonitoringStatus,
  PageOverviewRecord,
  PageSnapshotSummary,
  RegisteredSite,
  ScanPageChangeDetail,
  ScanPageResultRecord,
  ScanQueueSummaryResponse,
  ScanRunRecord,
  ScanStartPayload,
} from "../types";

export type ResultTab = "differences" | "all" | "changed" | "unchanged" | "failed";
export type CategoryFilter = "all" | "text" | "html" | "image" | "css_visual" | "api";

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function formatJsonValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

export function ScanRunStatusBadge({ scan }: { scan: ScanRunRecord }) {
  if (scan.status === "running") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2.5 py-0.5 text-[11px] font-medium text-sky-700 ring-1 ring-sky-200">
        <Loader2 className="h-3 w-3 animate-spin" />
        Running
      </span>
    );
  }
  if (scan.status === "failed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-[11px] font-medium text-rose-700 ring-1 ring-rose-200">
        <AlertCircle className="h-3 w-3" />
        Failed
      </span>
    );
  }
  if (
    scan.scan_status === "initial_baseline" ||
    scan.is_baseline ||
    scan.baseline_description === "Initial baseline created" ||
    scan.compare_against === "initial"
  ) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2.5 py-0.5 text-[11px] font-medium text-sky-700 ring-1 ring-sky-200">
        <CheckCircle2 className="h-3 w-3" />
        Initial Baseline
      </span>
    );
  }
  if (scan.changed_count > 0) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-800 ring-1 ring-amber-200">
        <AlertTriangle className="h-3 w-3" />
        Changed
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200">
      <CheckCircle2 className="h-3 w-3" />
      No Changes
    </span>
  );
}

export function PageResultBadge({ status }: { status: ScanPageResultRecord["result_status"] }) {
  if (status === "changed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 ring-1 ring-amber-200">
        Changed
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700 ring-1 ring-rose-200">
        Failed
      </span>
    );
  }
  if (status === "baseline") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2.5 py-0.5 text-[11px] font-medium text-sky-700 ring-1 ring-sky-200">
        Initial baseline created
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200">
      Unchanged
    </span>
  );
}

function SeverityBadge({ severity }: { severity: string | null | undefined }) {
  if (!severity) return null;
  const s = severity.toLowerCase();
  const cls =
    s === "critical" || s === "high"
      ? "bg-rose-50 text-rose-700 ring-rose-200"
      : s === "major" || s === "moderate" || s === "medium"
        ? "bg-amber-50 text-amber-800 ring-amber-200"
        : "bg-slate-100 text-slate-700 ring-slate-200";
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium uppercase ring-1 ${cls}`}>
      {severity}
    </span>
  );
}

function formatEvidenceAvailability(page: ScanPageResultRecord): string {
  const s = page.screenshot_generation_status;
  if (s === "skipped_api_only") return "API-only (no screenshot)";
  if (s === "minor_diff_only") return "Visual diff available";
  if (s === "full_before_after_diff" || page.before_screenshot_url || page.after_screenshot_url) {
    return "Before & after screenshots ready";
  }
  if (s === "baseline_saved") return "Baseline screenshot saved";
  if (s === "skipped_failed") return "Capture failed";
  return "No screenshot needed";
}

// ---------------------------------------------------------------------------
// Left Panel A: New Scan Form
// ---------------------------------------------------------------------------

const DEFAULT_CRAWL_DEPTH = 6;
const DEFAULT_MONITORING_SCOPE: MonitoringScope = "same_domain";

function normalizeMonitoringScope(scope: MonitoringScope | null | undefined): MonitoringScope {
  if (!scope) return DEFAULT_MONITORING_SCOPE;
  return scope === "include_subdomains" ? "subdomains" : scope;
}

export function NewScanPanel({
  sites,
  selectedSite,
  submitting,
  error,
  resetKey = 0,
  onStartScan,
}: {
  sites: RegisteredSite[];
  selectedSite?: RegisteredSite | null;
  submitting: boolean;
  error: string | null;
  resetKey?: number;
  onStartScan: (payload: ScanStartPayload) => Promise<void>;
}) {
  const [url, setUrl] = useState("");
  const [maxPages, setMaxPages] = useState(10);
  const [showSettings, setShowSettings] = useState(false);
  const [crawlDepth, setCrawlDepth] = useState(DEFAULT_CRAWL_DEPTH);
  const [sitemapUrl, setSitemapUrl] = useState("");
  const [monitoringScope, setMonitoringScope] = useState<MonitoringScope>(DEFAULT_MONITORING_SCOPE);
  const [discoverApiEndpoints, setDiscoverApiEndpoints] = useState(false);

  useEffect(() => {
    if (resetKey > 0) {
      setUrl("");
      setMaxPages(10);
      setCrawlDepth(DEFAULT_CRAWL_DEPTH);
      setSitemapUrl("");
      setMonitoringScope(DEFAULT_MONITORING_SCOPE);
      setDiscoverApiEndpoints(false);
    }
  }, [resetKey]);

  const prevSelectedSiteIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (!selectedSite) {
      if (prevSelectedSiteIdRef.current !== null) {
        setUrl("");
        setMaxPages(10);
        setCrawlDepth(DEFAULT_CRAWL_DEPTH);
        setSitemapUrl("");
        setMonitoringScope(DEFAULT_MONITORING_SCOPE);
        setDiscoverApiEndpoints(false);
      }
      prevSelectedSiteIdRef.current = null;
      return;
    }
    prevSelectedSiteIdRef.current = selectedSite.site_id;
    setUrl(selectedSite.base_url);
    setMaxPages(selectedSite.max_pages || 10);
    setCrawlDepth(selectedSite.crawl_depth ?? DEFAULT_CRAWL_DEPTH);
    setSitemapUrl(selectedSite.sitemap_url ?? "");
    setMonitoringScope(normalizeMonitoringScope(selectedSite.monitoring_scope));
    setDiscoverApiEndpoints(Boolean(selectedSite.discover_api_endpoints));
  }, [selectedSite]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = url.trim();
    if (!cleaned) return;
    await onStartScan({
      url: cleaned,
      max_pages: maxPages,
      include_summary: true,
      include_screenshots: true,
      crawl_depth: crawlDepth,
      sitemap_url: sitemapUrl.trim() ? sitemapUrl.trim() : null,
      monitoring_scope: monitoringScope,
      discover_api_endpoints: discoverApiEndpoints,
    });
  };

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-3 flex items-center gap-2">
        <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-teal-50 text-teal-700">
          <Play className="h-3.5 w-3.5" />
        </div>
        <div>
          <h2 className="text-sm font-semibold text-slate-900">New Scan</h2>
          <p className="text-[11px] text-slate-500">
            Automatically compares against the previous successful capture
          </p>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="space-y-3 text-xs">
        <div>
          <label htmlFor="scan-url" className="mb-1 block font-medium text-slate-700">
            Website URL
          </label>
          <input
            id="scan-url"
            type="url"
            required
            list="registered-site-urls"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://example.com"
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
          />
          {sites.length > 0 && (
            <datalist id="registered-site-urls">
              {sites.map((s) => (
                <option key={s.site_id} value={s.base_url}>
                  {s.name}
                </option>
              ))}
            </datalist>
          )}
        </div>

        <div className="flex items-end gap-2">
          <div className="flex-1">
            <label htmlFor="scan-max-pages" className="mb-1 block font-medium text-slate-700">
              Maximum pages to scan
            </label>
            <input
              id="scan-max-pages"
              type="number"
              min={1}
              max={1000}
              value={maxPages}
              onChange={(e) => setMaxPages(Math.max(1, Math.min(1000, Number(e.target.value) || 10)))}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-teal-500 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={() => setShowSettings((v) => !v)}
            className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11px] font-medium transition ${
              showSettings
                ? "border-teal-300 bg-teal-50 text-teal-800"
                : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
            }`}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            Discovery
          </button>
        </div>

        {showSettings && (
          <div className="space-y-2.5 rounded-lg border border-slate-200 bg-slate-50/80 p-3">
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label htmlFor="scan-crawl-depth" className="mb-1 block text-[11px] font-medium text-slate-700">
                  Crawl Depth
                </label>
                <input
                  id="scan-crawl-depth"
                  type="number"
                  min={0}
                  max={10}
                  value={crawlDepth}
                  onChange={(e) => setCrawlDepth(Math.max(0, Math.min(10, Number(e.target.value) || 0)))}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
                />
              </div>
              <div>
                <label htmlFor="scan-scope" className="mb-1 block text-[11px] font-medium text-slate-700">
                  Scope
                </label>
                <select
                  id="scan-scope"
                  value={monitoringScope === "include_subdomains" ? "subdomains" : monitoringScope}
                  onChange={(e) => setMonitoringScope(e.target.value as MonitoringScope)}
                  className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900"
                >
                  <option value="same_domain">Same Domain</option>
                  <option value="subdomains">Include Subdomains</option>
                  <option value="path_prefix">Path Prefix</option>
                </select>
              </div>
            </div>
            <div>
              <label htmlFor="scan-sitemap-url" className="mb-1 block text-[11px] font-medium text-slate-700">
                Custom Sitemap URL (optional)
              </label>
              <input
                id="scan-sitemap-url"
                type="url"
                value={sitemapUrl}
                onChange={(e) => setSitemapUrl(e.target.value)}
                placeholder="https://example.com/sitemap.xml"
                className="w-full rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-900 placeholder-slate-400"
              />
            </div>
            <label className="flex items-center gap-2 text-[11px] text-slate-700">
              <input
                type="checkbox"
                checked={discoverApiEndpoints}
                onChange={(e) => setDiscoverApiEndpoints(e.target.checked)}
                className="rounded border-slate-300 text-teal-600 focus:ring-teal-500"
              />
              Inventory passive JSON/XHR API endpoints
            </label>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-2 text-[11px] text-rose-800">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" />
            <span>{error}</span>
          </div>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-teal-600 px-3 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-teal-500 disabled:opacity-60"
        >
          {submitting ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Starting Scan…
            </>
          ) : (
            <>
              <Play className="h-3.5 w-3.5" />
              Start Scan
            </>
          )}
        </button>
      </form>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Left Panel: Registered Sites Filter & Queue Summary
// ---------------------------------------------------------------------------

export function RegisteredSitesPanel({
  sites,
  selectedSiteId,
  onSelectSite,
  onQuickScanSite,
  submittingScan,
}: {
  sites: RegisteredSite[];
  selectedSiteId: string | null;
  onSelectSite: (siteId: string | null) => void;
  onQuickScanSite?: (site: RegisteredSite) => Promise<void>;
  submittingScan?: boolean;
}) {
  if (sites.length === 0) return null;

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <Globe className="h-3.5 w-3.5 text-teal-600" />
          <h2 className="text-xs font-semibold text-slate-900">Registered Websites</h2>
        </div>
        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-600">
          {sites.length}
        </span>
      </div>

      <div className="flex flex-wrap gap-1.5">
        <button
          type="button"
          onClick={() => onSelectSite(null)}
          className={`rounded-lg px-2.5 py-1 text-[11px] font-medium transition ${
            selectedSiteId === null
              ? "bg-teal-600 text-white shadow-sm"
              : "bg-slate-100 text-slate-700 hover:bg-slate-200"
          }`}
        >
          All Sites
        </button>
        {sites.map((site) => {
          const active = site.site_id === selectedSiteId;
          return (
            <div key={site.site_id} className="inline-flex items-center gap-1">
              <button
                type="button"
                onClick={() => onSelectSite(active ? null : site.site_id)}
                title={`${site.base_url} · depth ${site.crawl_depth ?? DEFAULT_CRAWL_DEPTH} · ${site.monitoring_scope ?? DEFAULT_MONITORING_SCOPE}`}
                className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-[11px] font-medium transition ${
                  active
                    ? "bg-teal-600 text-white shadow-sm"
                    : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                }`}
              >
                <span className="max-w-[140px] truncate">{site.name || site.domain}</span>
                <span
                  className={`rounded px-1 text-[10px] ${
                    active ? "bg-teal-500 text-white" : "bg-white text-slate-600"
                  }`}
                >
                  {site.pages_discovered}p
                </span>
              </button>
              {active && onQuickScanSite && (
                <button
                  type="button"
                  disabled={submittingScan}
                  onClick={() => void onQuickScanSite(site)}
                  title="Scan Now using this site's saved discovery configuration"
                  className="inline-flex items-center gap-1 rounded-lg border border-teal-200 bg-teal-50 px-2 py-1 text-[10px] font-semibold text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                >
                  <Play className="h-2.5 w-2.5" />
                  Scan Now
                </button>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

export function QueueStatusPanel({
  queue,
}: {
  queue: ScanQueueSummaryResponse | null;
}) {
  if (!queue) return null;
  const totalJobs = queue.pending + queue.running + queue.completed + queue.failed;
  if (totalJobs === 0) return null;

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <ListChecks className="h-3.5 w-3.5 text-slate-500" />
          <h2 className="text-xs font-semibold text-slate-900">Scan Queue</h2>
        </div>
        <span className="text-[10px] text-slate-500">{totalJobs} total</span>
      </div>
      <div className="grid grid-cols-5 gap-1.5 text-center text-[10px]">
        <div className="rounded bg-slate-50 px-1.5 py-1">
          <span className="block font-semibold text-slate-800">{queue.pending}</span>
          <span className="text-slate-500">Pending</span>
        </div>
        <div className="rounded bg-sky-50 px-1.5 py-1">
          <span className="block font-semibold text-sky-800">{queue.running}</span>
          <span className="text-sky-600">Running</span>
        </div>
        <div className="rounded bg-emerald-50 px-1.5 py-1">
          <span className="block font-semibold text-emerald-800">{queue.completed}</span>
          <span className="text-emerald-600">Done</span>
        </div>
        <div className="rounded bg-amber-50 px-1.5 py-1">
          <span className="block font-semibold text-amber-800">{queue.retrying}</span>
          <span className="text-amber-600">Retry</span>
        </div>
        <div className="rounded bg-rose-50 px-1.5 py-1">
          <span className="block font-semibold text-rose-800">{queue.failed}</span>
          <span className="text-rose-600">Failed</span>
        </div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Left Panel B: Scan History
// ---------------------------------------------------------------------------

export function ScanHistoryPanel({
  scans,
  selectedScanId,
  loading,
  onSelectScan,
  onRemoveScan,
}: {
  scans: ScanRunRecord[];
  selectedScanId: string | null;
  loading: boolean;
  onSelectScan: (scanId: string) => void;
  onRemoveScan: (scanId: string) => Promise<void>;
}) {
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);

  const latestSuccessfulScanId = useMemo(
    () => scans.find((s) => s.status === "completed")?.scan_id ?? null,
    [scans]
  );

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-slate-500" />
          <h2 className="text-sm font-semibold text-slate-900">Scan History</h2>
        </div>
        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
          {scans.length}
        </span>
      </div>

      {loading && scans.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading scan history…
        </div>
      ) : scans.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 p-5 text-center text-xs text-slate-500">
          No scans or registered websites yet. Enter a website URL above and click{" "}
          <strong>Start Scan</strong> to register a site.
        </div>
      ) : (
        <div className="max-h-[540px] space-y-2 overflow-y-auto pr-0.5">
          {scans.map((scan) => {
            const active = scan.scan_id === selectedScanId;
            const isLatest = scan.scan_id === latestSuccessfulScanId;
            const isConfirming = confirmRemoveId === scan.scan_id;
            return (
              <div
                key={scan.scan_id}
                onClick={() => onSelectScan(scan.scan_id)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") onSelectScan(scan.scan_id);
                }}
                className={`cursor-pointer rounded-lg border p-3 text-left transition ${
                  active && isLatest
                    ? "border-2 border-teal-500 bg-teal-50/50 shadow-sm"
                    : isLatest
                      ? "border-2 border-teal-400 bg-teal-50/20 shadow-sm hover:border-teal-500"
                      : active
                        ? "border-teal-500 bg-teal-50/50 shadow-sm"
                        : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/70"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-semibold text-slate-900">
                      Scan #{scan.scan_number}
                    </span>
                    {isLatest && (
                      <span className="rounded bg-teal-100 px-1.5 py-0.5 text-[10px] font-semibold text-teal-800">
                        Latest
                      </span>
                    )}
                  </div>
                  <ScanRunStatusBadge scan={scan} />
                </div>

                <p className="mt-1 truncate text-xs font-medium text-slate-700" title={scan.url}>
                  {scan.url}
                </p>

                <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-slate-500">
                  <span>
                    <strong className={scan.changed_count > 0 ? "text-amber-700" : "text-slate-700"}>
                      {scan.changed_count}
                    </strong>{" "}
                    changed
                    {typeof scan.change_count === "number" && scan.change_count > 0
                      ? ` (${scan.change_count} changes)`
                      : ""}
                    {" · "}
                    {scan.pages_scanned} page{scan.pages_scanned === 1 ? "" : "s"}
                  </span>
                  <span className="truncate">{formatDateTime(scan.started_at)}</span>
                </div>
                {scan.previous_scan_number && (
                  <p className="mt-0.5 text-[10px] text-slate-500">
                    Compared with Scan #{scan.previous_scan_number}
                  </p>
                )}

                <div
                  className="mt-2 flex items-center justify-end gap-1.5"
                  onClick={(e) => e.stopPropagation()}
                >
                  {isConfirming ? (
                    <>
                      <span className="text-[10px] text-slate-500">Remove entry?</span>
                      <button
                        type="button"
                        disabled={removingId === scan.scan_id}
                        onClick={async () => {
                          setRemovingId(scan.scan_id);
                          try {
                            await onRemoveScan(scan.scan_id);
                            setConfirmRemoveId(null);
                          } finally {
                            setRemovingId(null);
                          }
                        }}
                        className="rounded bg-rose-600 px-2 py-0.5 text-[10px] font-medium text-white hover:bg-rose-500 disabled:opacity-50"
                      >
                        {removingId === scan.scan_id ? "Removing…" : "Remove"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmRemoveId(null)}
                        className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-100"
                      >
                        Cancel
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      title="Remove from scan history (preserves snapshots)"
                      onClick={() => setConfirmRemoveId(scan.scan_id)}
                      className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                    >
                      <Trash2 className="h-3 w-3" />
                      Remove
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function extractImageUrls(value: unknown, pageUrl?: string): string[] {
  const urls: string[] = [];
  const pushIfImageUrl = (raw: string) => {
    const trimmed = raw.trim();
    let resolved: string | null = null;
    if (/^https?:\/\/\S+/i.test(trimmed) || /^data:image\//i.test(trimmed)) {
      resolved = trimmed;
    } else if (/^\/\S+/.test(trimmed) && pageUrl) {
      try {
        resolved = new URL(trimmed, pageUrl).href;
      } catch {
        resolved = null;
      }
    }
    if (resolved && !urls.includes(resolved)) {
      urls.push(resolved);
    }
  };
  const visit = (node: unknown) => {
    if (!node) return;
    if (typeof node === "string") {
      pushIfImageUrl(node);
      return;
    }
    if (Array.isArray(node)) {
      node.forEach(visit);
      return;
    }
    if (typeof node === "object") {
      Object.values(node as Record<string, unknown>).forEach(visit);
    }
  };
  visit(value);
  return urls.slice(0, 4);
}

function ImageChangePreviewCard({ src, label }: { src: string; label: string }) {
  const [broken, setBroken] = useState(false);
  if (broken) {
    return (
      <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-500">
        <span className="font-medium text-slate-700">{label}:</span>{" "}
        <span className="break-all font-mono">{src}</span>
      </div>
    );
  }
  return (
    <div className="overflow-hidden rounded border border-slate-200 bg-white">
      <div className="border-b border-slate-100 bg-slate-50 px-2 py-1 text-[10px] font-medium text-slate-600">
        {label}
      </div>
      <div className="flex max-h-36 items-center justify-center bg-slate-50/40 p-2">
        <img
          src={src}
          alt={label}
          onError={() => setBroken(true)}
          className="max-h-28 w-auto object-contain"
        />
      </div>
      <div className="truncate border-t border-slate-100 px-2 py-1 font-mono text-[10px] text-slate-500">
        {src}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Safe Screenshot Image + Bounding-Box Overlay Preview
// ---------------------------------------------------------------------------

export type LightboxMode = "single" | "side-by-side" | "overlay";
export type EvidenceImageKey = "before" | "after" | "diff" | "snapshot";

interface ImageDimensions {
  width: number;
  height: number;
}

function normalizeValidRegions(regions?: ChangedRegion[] | null): ChangedRegion[] {
  if (!Array.isArray(regions)) return [];
  return regions.filter(
    (r) =>
      r != null &&
      Number.isFinite(r.x) &&
      Number.isFinite(r.y) &&
      Number.isFinite(r.width) &&
      Number.isFinite(r.height) &&
      r.width > 0 &&
      r.height > 0
  );
}

function SafeEvidenceImage({
  title,
  src,
  regions,
  showBoxes,
  selectedRegionIndex = null,
  onSelectRegion,
  coordinateReferenceWidth,
  onImageDimensions,
  unavailableText,
  onZoom,
  previewHeightClass = "max-h-64",
}: {
  title: string;
  src: string | null;
  regions?: ChangedRegion[];
  showBoxes?: boolean;
  selectedRegionIndex?: number | null;
  onSelectRegion?: (index: number | null) => void;
  coordinateReferenceWidth?: number | null;
  onImageDimensions?: (dims: ImageDimensions | null) => void;
  unavailableText: string;
  onZoom?: (src: string, title: string) => void;
  previewHeightClass?: string;
}) {
  const [failed, setFailed] = useState(false);
  const [naturalSize, setNaturalSize] = useState<ImageDimensions | null>(null);
  const validRegions = useMemo(() => normalizeValidRegions(regions), [regions]);

  useEffect(() => {
    setFailed(false);
    setNaturalSize(null);
    onImageDimensions?.(null);
  }, [src]);

  const coordScale =
    naturalSize &&
    coordinateReferenceWidth &&
    coordinateReferenceWidth > 0 &&
    naturalSize.width > 0
      ? naturalSize.width / coordinateReferenceWidth
      : 1;

  return (
    <div className="flex flex-col overflow-hidden rounded-lg border border-slate-200 bg-white">
      <div className="flex items-center justify-between gap-2 border-b border-slate-100 bg-slate-50 px-3 py-1.5 text-[11px] font-medium text-slate-700">
        <span className="truncate">{title}</span>
        <div className="flex shrink-0 items-center gap-1.5">
          {naturalSize && (
            <span className="hidden text-[10px] text-slate-400 sm:inline">
              {naturalSize.width}×{naturalSize.height}
            </span>
          )}
          {src && !failed && onZoom && (
            <button
              type="button"
              title={`Open ${title} in full-screen viewer`}
              aria-label={`Open ${title} in full-screen viewer`}
              onClick={(e) => {
                e.stopPropagation();
                onZoom(src, title);
              }}
              className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium text-slate-600 hover:bg-slate-200/70 hover:text-slate-900"
            >
              <Maximize2 className="h-3 w-3" />
              Full Screen
            </button>
          )}
        </div>
      </div>
      {!src || failed ? (
        <div className="flex h-44 flex-col items-center justify-center bg-slate-50 p-3 text-center text-[11px] text-slate-500">
          <ImageIcon className="mb-1.5 h-5 w-5 text-slate-300" />
          <span>{unavailableText}</span>
        </div>
      ) : (
        <div
          onClick={() => onZoom?.(src, title)}
          className={`relative ${previewHeightClass} overflow-auto bg-slate-100 p-1.5 ${
            onZoom ? "cursor-zoom-in" : ""
          }`}
        >
          <div className="relative inline-block w-full align-top">
            <img
              src={src}
              alt={title}
              draggable={false}
              onLoad={(e) => {
                const w = e.currentTarget.naturalWidth;
                const h = e.currentTarget.naturalHeight;
                if (w > 0 && h > 0) {
                  const dims = { width: w, height: h };
                  setNaturalSize(dims);
                  onImageDimensions?.(dims);
                }
              }}
              onError={() => {
                setFailed(true);
                setNaturalSize(null);
                onImageDimensions?.(null);
              }}
              className="block h-auto w-full select-none rounded border border-slate-200 bg-white"
            />
            {showBoxes && naturalSize && validRegions.length > 0 && (
              <svg
                viewBox={`0 0 ${naturalSize.width} ${naturalSize.height}`}
                preserveAspectRatio="none"
                className="pointer-events-none absolute inset-0 h-full w-full overflow-hidden rounded"
              >
                {validRegions.map((r, i) => {
                  const rx = Math.max(0, r.x * coordScale);
                  const ry = Math.max(0, r.y * coordScale);
                  const rw = Math.max(1, r.width * coordScale);
                  const rh = Math.max(1, r.height * coordScale);
                  const isSelected = selectedRegionIndex === i;
                  const baseStroke = Math.max(2, Math.round(naturalSize.width / 420));
                  const labelFont = Math.max(13, Math.round(naturalSize.width / 82));
                  const badgeW = Math.max(26, Math.round(labelFont * 1.9));
                  const badgeH = Math.max(18, Math.round(labelFont * 1.3));
                  const labelX = Math.min(naturalSize.width - badgeW - 2, rx);
                  const labelY = ry >= badgeH + 2 ? ry - badgeH - 2 : ry + 2;
                  return (
                    <g key={i}>
                      <rect
                        x={rx}
                        y={ry}
                        width={rw}
                        height={rh}
                        fill={
                          isSelected
                            ? "rgba(13, 148, 136, 0.24)"
                            : selectedRegionIndex !== null
                              ? "rgba(239, 68, 68, 0.06)"
                              : "rgba(239, 68, 68, 0.14)"
                        }
                        stroke={isSelected ? "#0d9488" : "#dc2626"}
                        strokeWidth={isSelected ? baseStroke * 1.6 : baseStroke}
                        strokeDasharray={isSelected || selectedRegionIndex === null ? undefined : "6 4"}
                        style={{ pointerEvents: onSelectRegion ? "all" : "none", cursor: onSelectRegion ? "pointer" : "default" }}
                        onClick={
                          onSelectRegion
                            ? (e) => {
                                e.stopPropagation();
                                onSelectRegion(isSelected ? null : i);
                              }
                            : undefined
                        }
                      />
                      <g
                        style={{ pointerEvents: onSelectRegion ? "all" : "none", cursor: onSelectRegion ? "pointer" : "default" }}
                        onClick={
                          onSelectRegion
                            ? (e) => {
                                e.stopPropagation();
                                onSelectRegion(isSelected ? null : i);
                              }
                            : undefined
                        }
                      >
                        <rect
                          x={labelX}
                          y={labelY}
                          width={badgeW}
                          height={badgeH}
                          rx={4}
                          fill={isSelected ? "#0d9488" : "#dc2626"}
                        />
                        <text
                          x={labelX + badgeW / 2}
                          y={labelY + badgeH * 0.72}
                          textAnchor="middle"
                          fontSize={labelFont}
                          fontWeight="700"
                          fill="#ffffff"
                        >
                          #{i + 1}
                        </text>
                      </g>
                    </g>
                  );
                })}
              </svg>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Detailed 8-Section Change Viewer (inside Expanded Page Card)
// ---------------------------------------------------------------------------

type DetailTab =
  | "summary"
  | "text"
  | "html"
  | "image"
  | "css_visual"
  | "api"
  | "screenshots"
  | "history";

function DetailedChangeViewer({
  page,
  includeScreenshots,
  onOpenLightbox,
}: {
  page: ScanPageResultRecord;
  includeScreenshots: boolean;
  onOpenLightbox: (
    page: ScanPageResultRecord,
    initialMode?: LightboxMode,
    initialImage?: EvidenceImageKey,
    initialRegionIndex?: number | null
  ) => void;
}) {
  const [activeTab, setActiveTab] = useState<DetailTab>("summary");
  const [comparison, setComparison] = useState<EventComparisonResponse | null>(null);
  const [evidence, setEvidence] = useState<ChangeEvidenceRecord | null>(null);
  const [snapshots, setSnapshots] = useState<PageSnapshotSummary[]>([]);
  const [loadingExtra, setLoadingExtra] = useState(false);
  const [rawDomExpanded, setRawDomExpanded] = useState(false);
  const [selectedRegionIndex, setSelectedRegionIndex] = useState<number | null>(null);
  const [beforeDims, setBeforeDims] = useState<ImageDimensions | null>(null);
  const [diffDims, setDiffDims] = useState<ImageDimensions | null>(null);

  useEffect(() => {
    setSelectedRegionIndex(null);
    setBeforeDims(null);
    setDiffDims(null);
  }, [page.result_id, page.event_id]);

  const loadExtra = useCallback(
    async (signal?: AbortSignal) => {
      setLoadingExtra(true);
      try {
        const [compRes, evRes, snapsRes] = await Promise.all([
          page.event_id
            ? fetchEventComparison(page.event_id, { signal }).catch((err) => {
                if (isAbortError(err)) throw err;
                return null;
              })
            : Promise.resolve(null),
          page.event_id
            ? fetchEventEvidence(page.event_id, { signal }).catch((err) => {
                if (isAbortError(err)) throw err;
                return null;
              })
            : Promise.resolve(null),
          page.page_id
            ? fetchPageSnapshots(page.page_id, 50, { signal }).catch((err) => {
                if (isAbortError(err)) throw err;
                return null;
              })
            : Promise.resolve(null),
        ]);
        if (signal?.aborted) return;
        setComparison(compRes);
        setEvidence(evRes);
        if (snapsRes?.snapshots) {
          setSnapshots(snapsRes.snapshots);
        }
      } catch (err) {
        if (isAbortError(err)) return;
      } finally {
        if (!signal?.aborted) {
          setLoadingExtra(false);
        }
      }
    },
    [page.event_id, page.page_id]
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadExtra(controller.signal);
    return () => controller.abort();
  }, [loadExtra]);

  const textDetails = useMemo(
    () => page.change_details.filter((d) => d.category === "Text Changes"),
    [page.change_details]
  );
  const htmlDetails = useMemo(
    () => page.change_details.filter((d) => d.category === "HTML / Structure"),
    [page.change_details]
  );
  const imageDetails = useMemo(
    () => page.change_details.filter((d) => d.category === "Image Changes"),
    [page.change_details]
  );
  const cssDetails = useMemo(
    () => page.change_details.filter((d) => d.category === "CSS / Visual"),
    [page.change_details]
  );
  const apiDetails = useMemo(
    () => page.change_details.filter((d) => d.category === "API / Data"),
    [page.change_details]
  );

  const beforeUrl = resolveMonitorAssetUrl(page.before_screenshot_url);
  const afterUrl = resolveMonitorAssetUrl(page.after_screenshot_url);
  const diffUrl = resolveMonitorAssetUrl(page.diff_screenshot_url);
  const snapShotUrl = resolveMonitorAssetUrl(page.snapshot_screenshot_url);

  const tabs: { id: DetailTab; label: string; badge?: string | number }[] = [
    { id: "summary", label: "1. Change Summary" },
    { id: "text", label: "2. Text", badge: page.category_flags.text ? textDetails.length || "✓" : undefined },
    { id: "html", label: "3. HTML / Structure", badge: page.category_flags.html ? htmlDetails.length || "✓" : undefined },
    { id: "image", label: "4. Images", badge: page.category_flags.image ? imageDetails.length || "✓" : undefined },
    { id: "css_visual", label: "5. CSS / Visual", badge: page.category_flags.css_visual ? cssDetails.length || "✓" : undefined },
    { id: "api", label: "6. API / Data", badge: page.category_flags.api ? apiDetails.length || "✓" : undefined },
    { id: "screenshots", label: "7. Screenshots" },
    { id: "history", label: "8. Snapshot History", badge: snapshots.length || undefined },
  ];

  const renderDetailsTable = (items: ScanPageChangeDetail[], emptyText: string) => {
    if (items.length === 0) {
      return (
        <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-3 py-4 text-xs text-slate-500">
          {emptyText}
        </p>
      );
    }
    return (
      <div className="overflow-x-auto rounded-lg border border-slate-200">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
            <tr>
              <th className="px-3 py-2 font-medium">What Changed</th>
              <th className="px-3 py-2 font-medium">Where</th>
              <th className="px-3 py-2 font-medium">Previous Value</th>
              <th className="px-3 py-2 font-medium">Current Value</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {items.map((item, idx) => (
              <tr key={idx}>
                <td className="px-3 py-2 font-medium text-slate-800">{item.what}</td>
                <td className="px-3 py-2 text-slate-600">{item.where || "—"}</td>
                <td className="max-w-[200px] break-words px-3 py-2 text-rose-700">
                  {formatJsonValue(item.previous_value)}
                </td>
                <td className="max-w-[200px] break-words px-3 py-2 text-emerald-700">
                  {formatJsonValue(item.current_value)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  };

  return (
    <div className="mt-3 border-t border-slate-200 pt-3 space-y-3">
      {/* 8-Section Sub-Navigation */}
      <div className="flex flex-wrap gap-1.5">
        {tabs.map((t) => {
          const isCurrent = activeTab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setActiveTab(t.id)}
              className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${isCurrent
                ? "bg-teal-600 text-white"
                : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                }`}
            >
              <span>{t.label}</span>
              {t.badge !== undefined && (
                <span
                  className={`rounded-full px-1.5 py-0.2 text-[10px] ${isCurrent ? "bg-teal-500 text-white" : "bg-white text-slate-600"
                    }`}
                >
                  {t.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {loadingExtra && (
        <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading full comparison details…
        </div>
      )}

      {/* 1. Change Summary */}
      {activeTab === "summary" && (
        <div className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2 text-[11px] text-slate-600">
            <span>
              <strong>Comparison:</strong>{" "}
              {page.comparison_label ||
                (page.result_status === "baseline" ? "Not available" : "Previous successful capture")}
            </span>
            {page.previous_captured_at && (
              <span>
                <strong>Previous capture:</strong> {formatDateTime(page.previous_captured_at)}
              </span>
            )}
            {page.current_captured_at && (
              <span>
                <strong>Current capture:</strong> {formatDateTime(page.current_captured_at)}
              </span>
            )}
          </div>
          <div className="grid gap-2 sm:grid-cols-5">
            {(
              [
                { key: "text", label: "Text Changes" },
                { key: "html", label: "HTML / Structure" },
                { key: "image", label: "Image Changes" },
                { key: "css_visual", label: "CSS / Visual" },
                { key: "api", label: "API / Data" },
              ] as const
            ).map((cat) => {
              const detected = Boolean(page.category_flags[cat.key]);
              return (
                <div
                  key={cat.key}
                  className={`rounded-lg border px-2.5 py-2 ${detected
                    ? "border-amber-200 bg-amber-50/70 text-amber-900"
                    : "border-slate-200 bg-slate-50/70 text-slate-500"
                    }`}
                >
                  <span className="block text-[10px] font-medium uppercase">{cat.label}</span>
                  <span className="mt-0.5 block text-xs font-semibold">
                    {detected ? "Detected" : page.result_status === "changed" ? "Not triggered" : "Not available"}
                  </span>
                </div>
              );
            })}
          </div>

          {page.change_details.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border border-slate-200">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2 font-medium">Category</th>
                    <th className="px-3 py-2 font-medium">What Changed</th>
                    <th className="px-3 py-2 font-medium">Where</th>
                    <th className="px-3 py-2 font-medium">Previous → Current</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {page.change_details.map((d, idx) => (
                    <tr key={idx}>
                      <td className="whitespace-nowrap px-3 py-2 font-medium text-slate-700">
                        {d.category}
                      </td>
                      <td className="px-3 py-2 text-slate-800">{d.what}</td>
                      <td className="px-3 py-2 text-slate-600">{d.where}</td>
                      <td className="max-w-[260px] break-words px-3 py-2 text-[11px]">
                        <span className="text-rose-700">{formatJsonValue(d.previous_value)}</span>
                        {" → "}
                        <span className="text-emerald-700">{formatJsonValue(d.current_value)}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-3 text-slate-500">
              {page.summary_lines[0] || "No change differences recorded for this page."}
            </p>
          )}
        </div>
      )}

      {/* 2. Text Differences */}
      {activeTab === "text" &&
        renderDetailsTable(
          textDetails,
          page.category_flags.text
            ? "Text change flagged on page DOM."
            : "Not available — no text content changes detected on this page."
        )}

      {/* 3. HTML / Structure Differences */}
      {activeTab === "html" && (
        <div className="space-y-3 text-xs">
          {comparison ? (
            <div className="grid gap-3 sm:grid-cols-3">
              <div className="rounded-lg border border-emerald-200 bg-white p-3">
                <p className="font-semibold text-emerald-800">
                  Added Elements &amp; Sections (
                  {comparison.added_elements.length + comparison.added_sections.length})
                </p>
                <div className="mt-1.5 max-h-36 space-y-1 overflow-y-auto font-mono text-[11px] text-emerald-900">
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
              <div className="rounded-lg border border-rose-200 bg-white p-3">
                <p className="font-semibold text-rose-800">
                  Removed Elements &amp; Sections (
                  {comparison.removed_elements.length + comparison.removed_sections.length})
                </p>
                <div className="mt-1.5 max-h-36 space-y-1 overflow-y-auto font-mono text-[11px] text-rose-900">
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
              <div className="rounded-lg border border-amber-200 bg-white p-3">
                <p className="font-semibold text-amber-800">
                  Modified Sections &amp; Elements (
                  {comparison.modified_elements.length + comparison.changed_sections.length})
                </p>
                <div className="mt-1.5 max-h-36 space-y-1 overflow-y-auto font-mono text-[11px] text-amber-900">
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
          ) : (
            renderDetailsTable(
              htmlDetails,
              "Not available — no structural HTML changes detected on this page."
            )
          )}

          {comparison && comparison.unified_dom_diff.length > 0 && (
            <div className="rounded-lg border border-slate-200 bg-slate-50">
              <button
                type="button"
                onClick={() => setRawDomExpanded((v) => !v)}
                className="flex w-full items-center justify-between px-3 py-2 text-left text-xs font-medium text-slate-700 hover:bg-slate-100"
              >
                <span className="inline-flex items-center gap-1.5">
                  <FileCode2 className="h-3.5 w-3.5" />
                  Raw Normalized HTML / DOM Line Diff ({comparison.unified_dom_diff.length} lines)
                </span>
                {rawDomExpanded ? (
                  <ChevronDown className="h-3.5 w-3.5" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5" />
                )}
              </button>
              {rawDomExpanded && (
                <pre className="max-h-60 overflow-auto border-t border-slate-200 bg-white p-3 text-[11px] leading-relaxed">
                  {comparison.unified_dom_diff.map((line, idx) => (
                    <div
                      key={idx}
                      className={
                        line.startsWith("+") && !line.startsWith("+++")
                          ? "bg-emerald-50 text-emerald-900"
                          : line.startsWith("-") && !line.startsWith("---")
                            ? "bg-rose-50 text-rose-900"
                            : "text-slate-600"
                      }
                    >
                      {line}
                    </div>
                  ))}
                </pre>
              )}
            </div>
          )}
        </div>
      )}

      {/* 4. Image Differences */}
      {activeTab === "image" && (
        <div className="space-y-3">
          {renderDetailsTable(
            imageDetails,
            "Not available — no image replacement or image URL changes detected on this page."
          )}
          {imageDetails.some(
            (item) =>
              extractImageUrls(item.previous_value, page.url).length > 0 ||
              extractImageUrls(item.current_value, page.url).length > 0
          ) && (
              <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                <p className="text-xs font-semibold text-slate-800">Changed Image Previews</p>
                <div className="space-y-2.5">
                  {imageDetails.map((item, idx) => {
                    const prevUrls = extractImageUrls(item.previous_value, page.url);
                    const currUrls = extractImageUrls(item.current_value, page.url);
                    if (prevUrls.length === 0 && currUrls.length === 0) return null;
                    return (
                      <div key={idx} className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        <div className="space-y-1.5">
                          {prevUrls.length > 0 ? (
                            prevUrls.map((u) => (
                              <ImageChangePreviewCard key={`old-${u}`} src={u} label="Previous Image" />
                            ))
                          ) : (
                            <div className="rounded border border-dashed border-slate-200 bg-white px-2.5 py-2 text-[11px] text-slate-400">
                              No previous image
                            </div>
                          )}
                        </div>
                        <div className="space-y-1.5">
                          {currUrls.length > 0 ? (
                            currUrls.map((u) => (
                              <ImageChangePreviewCard key={`new-${u}`} src={u} label="Current Image" />
                            ))
                          ) : (
                            <div className="rounded border border-dashed border-slate-200 bg-white px-2.5 py-2 text-[11px] text-slate-400">
                              Image removed
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
        </div>
      )}

      {/* 5. CSS / Visual Differences */}
      {activeTab === "css_visual" && (
        <div className="space-y-3">
          {renderDetailsTable(
            cssDetails,
            "Not available — no CSS, font, color, layout, or visibility changes detected on this page."
          )}
          {evidence && evidence.changed_regions.length > 0 && (
            <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs">
              <p className="font-semibold text-slate-800">
                Visual Difference Regions ({evidence.changed_regions.length}) —{" "}
                {evidence.difference_percentage !== null
                  ? `${evidence.difference_percentage.toFixed(2)}% overall difference`
                  : "Area summary"}
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                {evidence.changed_regions.map((r, idx) => (
                  <span
                    key={idx}
                    className="rounded border border-slate-200 bg-white px-2 py-1 font-mono text-[11px] text-slate-700"
                  >
                    #{idx + 1} ({r.region_type}): x={r.x}, y={r.y}, {r.width}×{r.height}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* 6. API / Data Differences */}
      {activeTab === "api" && (
        <div className="space-y-3">
          {comparison?.api_diff?.changes && comparison.api_diff.changes.length > 0
            ? renderDetailsTable(
              comparison.api_diff.changes.map((c) => ({
                category: "API / Data",
                what: `${c.kind ?? c.change_type ?? "modified"} at ${c.path ?? c.field_path ?? "$"}`,
                where: c.endpoint ?? "Public JSON API",
                previous_value: c.before ?? c.old_value,
                current_value: c.after ?? c.new_value,
              })),
              "No API changes."
            )
            : renderDetailsTable(
              apiDetails,
              "Not available — no public JSON/API payload changes detected on this page."
            )}
        </div>
      )}

      {/* 7. Before & After Screenshots */}
      {activeTab === "screenshots" && (() => {
        const validRegions = normalizeValidRegions(evidence?.changed_regions);
        const refWidth = beforeDims?.width ?? diffDims?.width ?? null;
        const activeRegion =
          selectedRegionIndex !== null && validRegions[selectedRegionIndex]
            ? validRegions[selectedRegionIndex]
            : null;
        return (
          <div className="space-y-3 text-xs">
            {!includeScreenshots ? (
              <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-slate-500">
                Highlighted screenshots were turned off for this scan.
              </p>
            ) : page.result_status === "changed" ? (
              page.screenshot_generation_status === "skipped_api_only" ? (
                <div className="rounded-lg border border-sky-200 bg-sky-50 px-3 py-3 text-sky-900">
                  <strong>Public JSON/API Change Only:</strong> Structured API data changed with
                  identical visual appearance, so extra screenshots were skipped.
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] text-slate-600">
                      Policy:{" "}
                      <strong>{page.screenshot_generation_status.replace(/_/g, " ")}</strong>
                      {evidence?.difference_percentage !== null &&
                        evidence?.difference_percentage !== undefined && (
                          <> · {evidence.difference_percentage.toFixed(2)}% visual difference</>
                        )}
                    </span>
                    {(beforeUrl || afterUrl || diffUrl) && (
                      <div className="flex items-center gap-2">
                        {selectedRegionIndex !== null && (
                          <button
                            type="button"
                            onClick={() => setSelectedRegionIndex(null)}
                            className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
                          >
                            <X className="h-3 w-3" />
                            Clear Selection
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() =>
                            onOpenLightbox(
                              page,
                              "side-by-side",
                              beforeUrl ? "before" : diffUrl ? "diff" : "after",
                              selectedRegionIndex
                            )
                          }
                          className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-teal-700 hover:bg-teal-50"
                        >
                          <Columns2 className="h-3.5 w-3.5" />
                          Open Full Comparison Viewer
                        </button>
                      </div>
                    )}
                  </div>

                  {validRegions.length > 0 && (
                    <div className="rounded-lg border border-slate-200 bg-slate-50/80 p-2.5 space-y-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-[11px] font-medium text-slate-700">
                          Changed Regions ({validRegions.length}) — click to highlight:
                        </span>
                        {validRegions.map((r, idx) => {
                          const active = selectedRegionIndex === idx;
                          return (
                            <button
                              key={idx}
                              type="button"
                              onClick={() => setSelectedRegionIndex(active ? null : idx)}
                              className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-mono text-[11px] font-medium transition ${
                                active
                                  ? "bg-teal-600 text-white shadow-sm"
                                  : "border border-slate-200 bg-white text-slate-700 hover:border-teal-400 hover:text-teal-800"
                              }`}
                            >
                              #{idx + 1} · {r.region_type} ({r.width}×{r.height})
                            </button>
                          );
                        })}
                      </div>
                      {activeRegion && selectedRegionIndex !== null && (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-teal-200 bg-teal-50/70 px-2.5 py-1.5 text-[11px] text-teal-950">
                          <div className="space-y-0.5">
                            <p className="font-semibold">
                              Selected Region #{selectedRegionIndex + 1} ({activeRegion.region_type})
                            </p>
                            <p className="font-mono text-[10px] text-teal-800">
                              Origin ({activeRegion.x}, {activeRegion.y}) · Size {activeRegion.width}×
                              {activeRegion.height}px · Changed ratio{" "}
                              {(activeRegion.change_ratio * 100).toFixed(1)}%
                              {activeRegion.confirmed ? " · Confirmed" : ""}
                            </p>
                            {activeRegion.ocr_text && (
                              <p className="text-[11px] text-slate-700">
                                OCR text: “{activeRegion.ocr_text}”
                              </p>
                            )}
                          </div>
                          {page.change_details[0] && (
                            <span className="rounded bg-white/80 px-2 py-0.5 text-[10px] text-slate-700 ring-1 ring-teal-200">
                              {page.change_details[0].category}: {page.change_details[0].what}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="grid gap-3 md:grid-cols-2">
                    <SafeEvidenceImage
                      title="Before Screenshot"
                      src={beforeUrl}
                      regions={validRegions}
                      showBoxes
                      selectedRegionIndex={selectedRegionIndex}
                      onSelectRegion={setSelectedRegionIndex}
                      coordinateReferenceWidth={refWidth}
                      onImageDimensions={setBeforeDims}
                      unavailableText="Previous baseline screenshot unavailable."
                      onZoom={() =>
                        onOpenLightbox(page, "single", "before", selectedRegionIndex)
                      }
                    />
                    <SafeEvidenceImage
                      title="After Screenshot"
                      src={afterUrl}
                      regions={validRegions}
                      showBoxes
                      selectedRegionIndex={selectedRegionIndex}
                      onSelectRegion={setSelectedRegionIndex}
                      coordinateReferenceWidth={refWidth}
                      unavailableText={
                        page.screenshot_generation_status === "minor_diff_only"
                          ? "Minor change policy generated diff only (open Snapshot History for full snapshot)."
                          : "After screenshot unavailable."
                      }
                      onZoom={() =>
                        onOpenLightbox(page, "single", "after", selectedRegionIndex)
                      }
                    />
                  </div>
                  <SafeEvidenceImage
                    title="Highlighted Difference"
                    src={diffUrl}
                    regions={validRegions}
                    showBoxes
                    selectedRegionIndex={selectedRegionIndex}
                    onSelectRegion={setSelectedRegionIndex}
                    coordinateReferenceWidth={refWidth}
                    onImageDimensions={setDiffDims}
                    previewHeightClass="max-h-72"
                    unavailableText="Difference screenshot unavailable for this event."
                    onZoom={() =>
                      onOpenLightbox(page, "single", "diff", selectedRegionIndex)
                    }
                  />
                </div>
              )
            ) : snapShotUrl ? (
              <div className="max-w-lg">
                <SafeEvidenceImage
                  title={`Current Snapshot v${page.current_version_number ?? 1}`}
                  src={snapShotUrl}
                  unavailableText="Screenshot unavailable."
                  onZoom={() => onOpenLightbox(page, "single", "snapshot", null)}
                />
              </div>
            ) : (
              <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-slate-500">
                No screenshots were generated because no meaningful change occurred (or the capture failed).
              </p>
            )}
          </div>
        );
      })()}

      {/* 8. Snapshot History */}
      {activeTab === "history" && (
        <div className="space-y-3 text-xs">
          {!page.page_id || snapshots.length === 0 ? (
            <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-slate-500">
              No stored snapshot history available for this page yet.
            </p>
          ) : (
            <div className="max-h-56 divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-200">
              {snapshots.map((s) => (
                <div
                  key={s.snapshot_id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                >
                  <div>
                    <div className="flex items-center gap-1.5">
                      <span className="font-semibold text-slate-900">Snapshot v{s.version_number}</span>
                      {s.is_active_baseline && (
                        <span className="rounded-full bg-teal-100 px-2 py-0.5 text-[10px] font-semibold text-teal-800">
                          Latest Baseline
                        </span>
                      )}
                    </div>
                    <p className="text-[11px] text-slate-500">
                      {formatDateTime(s.captured_at)} · {s.component_count} components ·{" "}
                      {s.layout_count} layout items
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    {s.snapshot_id && (
                      <a
                        href={resolveSnapshotScreenshotUrl(s.snapshot_id)}
                        target="_blank"
                        rel="noreferrer"
                        className="text-[11px] font-medium text-sky-700 hover:underline"
                      >
                        Screenshot
                      </a>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Highlighted Screenshot & Full-Screen Evidence Viewer Modal
// ---------------------------------------------------------------------------

export function ScreenshotLightboxModal({
  page,
  initialMode = "side-by-side",
  initialImage = "before",
  initialRegionIndex = null,
  onClose,
}: {
  page: ScanPageResultRecord | null;
  initialMode?: LightboxMode;
  initialImage?: EvidenceImageKey;
  initialRegionIndex?: number | null;
  onClose: () => void;
}) {
  const [mode, setMode] = useState<LightboxMode>(initialMode);
  const [activeImageKey, setActiveImageKey] = useState<EvidenceImageKey>(initialImage);
  const [overlayOpacity, setOverlayOpacity] = useState(50);
  const [showBoxes, setShowBoxes] = useState(true);
  const [zoomMode, setZoomMode] = useState<"fit" | "custom">("fit");
  const [zoomPercent, setZoomPercent] = useState(100);
  const [selectedRegionIndex, setSelectedRegionIndex] = useState<number | null>(initialRegionIndex);
  const [evidence, setEvidence] = useState<ChangeEvidenceRecord | null>(null);
  const [singleDims, setSingleDims] = useState<ImageDimensions | null>(null);
  const [beforeDims, setBeforeDims] = useState<ImageDimensions | null>(null);
  const [diffDims, setDiffDims] = useState<ImageDimensions | null>(null);
  const [overlayDims, setOverlayDims] = useState<ImageDimensions | null>(null);
  const [probedRefWidth, setProbedRefWidth] = useState<number | null>(null);
  const [singleFailed, setSingleFailed] = useState(false);

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [isPanning, setIsPanning] = useState(false);
  const panOriginRef = useRef<{ x: number; y: number; scrollLeft: number; scrollTop: number } | null>(null);

  const availableImages = useMemo(() => {
    if (!page) return [];
    const list: { key: EvidenceImageKey; label: string; src: string }[] = [];
    const b = resolveMonitorAssetUrl(page.before_screenshot_url);
    const a = resolveMonitorAssetUrl(page.after_screenshot_url);
    const d = resolveMonitorAssetUrl(page.diff_screenshot_url);
    const s = resolveMonitorAssetUrl(page.snapshot_screenshot_url);
    if (b) list.push({ key: "before", label: "Before Screenshot", src: b });
    if (a) list.push({ key: "after", label: "After Screenshot", src: a });
    if (d) list.push({ key: "diff", label: "Difference Screenshot", src: d });
    if (list.length === 0 && s) list.push({ key: "snapshot", label: "Snapshot Screenshot", src: s });
    return list;
  }, [page]);

  const pageKey = page?.result_id ?? null;
  const pageEventId = page?.event_id ?? null;
  const pageBeforeUrl = page?.before_screenshot_url ?? null;
  const pageDiffUrl = page?.diff_screenshot_url ?? null;

  useEffect(() => {
    setMode(initialMode);
    setSelectedRegionIndex(initialRegionIndex ?? null);
    setZoomMode("fit");
    setZoomPercent(100);
    setSingleDims(null);
    setBeforeDims(null);
    setDiffDims(null);
    setOverlayDims(null);
    setProbedRefWidth(null);
    setSingleFailed(false);
    if (!pageKey) {
      setEvidence(null);
      return;
    }
    if (availableImages.some((img) => img.key === initialImage)) {
      setActiveImageKey(initialImage);
    } else if (availableImages.length > 0) {
      setActiveImageKey(availableImages[0].key);
    }
    const refSrc =
      resolveMonitorAssetUrl(pageBeforeUrl) ??
      resolveMonitorAssetUrl(pageDiffUrl);
    const controller = new AbortController();
    let cancelled = false;
    let probe: HTMLImageElement | null = null;
    if (refSrc) {
      probe = new window.Image();
      probe.onload = () => {
        if (!cancelled && probe && probe.naturalWidth > 0) {
          setProbedRefWidth(probe.naturalWidth);
        }
      };
      probe.src = refSrc;
    }
    if (!pageEventId) {
      setEvidence(null);
      return () => {
        cancelled = true;
        if (probe) {
          probe.onload = null;
          probe.onerror = null;
        }
        controller.abort();
      };
    }
    fetchEventEvidence(pageEventId, { signal: controller.signal })
      .then((res) => {
        if (!cancelled) setEvidence(res);
      })
      .catch((err) => {
        if (!cancelled && !isAbortError(err)) setEvidence(null);
      });
    return () => {
      cancelled = true;
      if (probe) {
        probe.onload = null;
        probe.onerror = null;
      }
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pageKey, pageEventId, pageBeforeUrl, pageDiffUrl, initialMode, initialImage, initialRegionIndex]);

  useEffect(() => {
    setSingleDims(null);
    setSingleFailed(false);
  }, [activeImageKey]);

  const activeSingleImage = useMemo(
    () => availableImages.find((img) => img.key === activeImageKey) ?? availableImages[0] ?? null,
    [availableImages, activeImageKey]
  );

  const activeSingleIdx = useMemo(
    () =>
      activeSingleImage
        ? availableImages.findIndex((img) => img.key === activeSingleImage.key)
        : -1,
    [availableImages, activeSingleImage]
  );

  const stepImage = useCallback(
    (delta: -1 | 1) => {
      if (availableImages.length <= 1 || activeSingleIdx < 0) return;
      const nextIdx = (activeSingleIdx + delta + availableImages.length) % availableImages.length;
      setActiveImageKey(availableImages[nextIdx].key);
    },
    [availableImages, activeSingleIdx]
  );

  useEffect(() => {
    if (!page) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      } else if (mode === "single" && e.key === "ArrowLeft") {
        e.preventDefault();
        stepImage(-1);
      } else if (mode === "single" && e.key === "ArrowRight") {
        e.preventDefault();
        stepImage(1);
      } else if (e.key === "+" || e.key === "=") {
        setZoomMode("custom");
        setZoomPercent((z) => Math.min(400, z + 25));
      } else if (e.key === "-") {
        setZoomMode("custom");
        setZoomPercent((z) => Math.max(25, z - 25));
      } else if (e.key === "0") {
        setZoomMode("fit");
        setZoomPercent(100);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [page, mode, onClose, stepImage]);

  const validRegions = useMemo(() => normalizeValidRegions(evidence?.changed_regions), [evidence]);
  const refWidth = beforeDims?.width ?? diffDims?.width ?? probedRefWidth ?? singleDims?.width ?? null;

  // Center viewport on selected region when zoomed in
  useEffect(() => {
    if (
      mode !== "single" ||
      zoomMode !== "custom" ||
      selectedRegionIndex === null ||
      !singleDims ||
      !viewportRef.current
    ) {
      return;
    }
    const region = validRegions[selectedRegionIndex];
    if (!region) return;
    const el = viewportRef.current;
    const scale = zoomPercent / 100;
    const coordScale = refWidth && refWidth > 0 ? singleDims.width / refWidth : 1;
    const targetCx = (region.x + region.width / 2) * coordScale * scale;
    const targetCy = (region.y + region.height / 2) * coordScale * scale;
    el.scrollTo({
      left: Math.max(0, targetCx - el.clientWidth / 2),
      top: Math.max(0, targetCy - el.clientHeight / 2),
      behavior: "smooth",
    });
  }, [mode, zoomMode, zoomPercent, selectedRegionIndex, singleDims, validRegions, refWidth]);

  if (!page) return null;
  const beforeUrl = resolveMonitorAssetUrl(page.before_screenshot_url);
  const afterUrl = resolveMonitorAssetUrl(page.after_screenshot_url);
  const diffUrl = resolveMonitorAssetUrl(page.diff_screenshot_url);

  const selectedRegion =
    selectedRegionIndex !== null && validRegions[selectedRegionIndex]
      ? validRegions[selectedRegionIndex]
      : null;

  const canPan = mode === "single" && zoomMode === "custom";

  const handlePanMouseDown = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (!canPan || !viewportRef.current) return;
    if (e.button !== 0) return;
    setIsPanning(true);
    panOriginRef.current = {
      x: e.clientX,
      y: e.clientY,
      scrollLeft: viewportRef.current.scrollLeft,
      scrollTop: viewportRef.current.scrollTop,
    };
  };

  const handlePanMouseMove = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (!isPanning || !panOriginRef.current || !viewportRef.current) return;
    const dx = e.clientX - panOriginRef.current.x;
    const dy = e.clientY - panOriginRef.current.y;
    viewportRef.current.scrollLeft = panOriginRef.current.scrollLeft - dx;
    viewportRef.current.scrollTop = panOriginRef.current.scrollTop - dy;
  };

  const stopPanning = () => {
    setIsPanning(false);
    panOriginRef.current = null;
  };

  const singleCoordScale =
    singleDims && refWidth && refWidth > 0 ? singleDims.width / refWidth : 1;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Screenshot Evidence Viewer"
      className="fixed inset-0 z-50 flex flex-col bg-slate-950/90 p-2 sm:p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="mx-auto flex w-full max-w-7xl flex-wrap items-center justify-between gap-2 rounded-t-xl border border-slate-200 bg-white px-4 py-2.5"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-sm font-semibold text-slate-900">
            {page.title || page.url} — Visual Evidence
          </h3>
          <p className="truncate text-[11px] text-slate-500">
            {page.content_change_count} content change(s) · {page.visual_change_count} visual
            difference(s)
            {singleDims && mode === "single" && (
              <> · Original {singleDims.width}×{singleDims.height}px</>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {/* View Mode Switcher */}
          <div className="flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
            <button
              type="button"
              onClick={() => setMode("single")}
              className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                mode === "single" ? "bg-teal-600 text-white" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Full Screen
            </button>
            {availableImages.length >= 2 && (
              <button
                type="button"
                onClick={() => setMode("side-by-side")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                  mode === "side-by-side"
                    ? "bg-teal-600 text-white"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Side-by-Side
              </button>
            )}
            {beforeUrl && afterUrl && (
              <button
                type="button"
                onClick={() => setMode("overlay")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                  mode === "overlay"
                    ? "bg-teal-600 text-white"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                Overlay
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => setShowBoxes((v) => !v)}
            className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium ${
              showBoxes
                ? "border-teal-500 bg-teal-50 text-teal-800"
                : "border-slate-200 text-slate-600 hover:bg-slate-50"
            }`}
          >
            {showBoxes ? "Highlights On" : "Highlights Off"}
          </button>

          {selectedRegionIndex !== null && (
            <button
              type="button"
              onClick={() => setSelectedRegionIndex(null)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
            >
              <X className="h-3 w-3" />
              Clear Region
            </button>
          )}

          {/* Zoom Controls */}
          <div className="flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 p-0.5">
            {mode === "single" && (
              <>
                <button
                  type="button"
                  onClick={() => {
                    setZoomMode("fit");
                    setZoomPercent(100);
                  }}
                  className={`rounded px-2 py-1 text-[11px] font-medium ${
                    zoomMode === "fit" ? "bg-slate-800 text-white" : "text-slate-600 hover:bg-slate-200/70"
                  }`}
                >
                  Fit
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setZoomMode("custom");
                    setZoomPercent(100);
                  }}
                  className={`rounded px-2 py-1 text-[11px] font-medium ${
                    zoomMode === "custom" && zoomPercent === 100
                      ? "bg-slate-800 text-white"
                      : "text-slate-600 hover:bg-slate-200/70"
                  }`}
                >
                  100%
                </button>
              </>
            )}
            <button
              type="button"
              title="Zoom out"
              aria-label="Zoom out"
              onClick={() => {
                setZoomMode("custom");
                setZoomPercent((z) => Math.max(25, z - 25));
              }}
              className="rounded p-1 text-slate-600 hover:bg-slate-200/70"
            >
              <ZoomOut className="h-3.5 w-3.5" />
            </button>
            <span className="w-11 text-center text-[11px] font-medium text-slate-700">
              {mode === "single" && zoomMode === "fit" ? "Fit" : `${zoomPercent}%`}
            </span>
            <button
              type="button"
              title="Zoom in"
              aria-label="Zoom in"
              onClick={() => {
                setZoomMode("custom");
                setZoomPercent((z) => Math.min(400, z + 25));
              }}
              className="rounded p-1 text-slate-600 hover:bg-slate-200/70"
            >
              <ZoomIn className="h-3.5 w-3.5" />
            </button>
          </div>

          <button
            type="button"
            aria-label="Close modal"
            title="Close (Esc)"
            onClick={onClose}
            className="rounded-lg border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-100 hover:text-slate-900"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Single-image Navigation + Region Strip */}
      {(mode === "single" && availableImages.length > 0) || validRegions.length > 0 ? (
        <div
          className="mx-auto flex w-full max-w-7xl flex-wrap items-center justify-between gap-2 border-x border-b border-slate-200 bg-slate-50 px-4 py-2 text-xs"
          onClick={(e) => e.stopPropagation()}
        >
          {mode === "single" && availableImages.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                disabled={availableImages.length <= 1}
                onClick={() => stepImage(-1)}
                title="Previous image (Left arrow)"
                className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
              >
                <ArrowLeft className="h-3 w-3" />
                Prev
              </button>
              {availableImages.map((img) => {
                const isActive = activeSingleImage?.key === img.key;
                return (
                  <button
                    key={img.key}
                    type="button"
                    onClick={() => setActiveImageKey(img.key)}
                    className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                      isActive
                        ? "bg-teal-600 text-white shadow-sm"
                        : "border border-slate-200 bg-white text-slate-700 hover:bg-slate-100"
                    }`}
                  >
                    {img.label}
                  </button>
                );
              })}
              <button
                type="button"
                disabled={availableImages.length <= 1}
                onClick={() => stepImage(1)}
                title="Next image (Right arrow)"
                className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
              >
                Next
                <ArrowRight className="h-3 w-3" />
              </button>
              {canPan && (
                <span className="ml-1 hidden items-center gap-1 text-[11px] text-slate-500 md:inline-flex">
                  <Move className="h-3 w-3" /> Drag to pan
                </span>
              )}
            </div>
          ) : (
            <div />
          )}

          {validRegions.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-medium text-slate-600">Regions:</span>
              {validRegions.map((r, idx) => {
                const active = selectedRegionIndex === idx;
                return (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => setSelectedRegionIndex(active ? null : idx)}
                    className={`rounded px-2 py-0.5 font-mono text-[10px] font-semibold transition ${
                      active
                        ? "bg-teal-600 text-white"
                        : "border border-slate-200 bg-white text-slate-700 hover:border-teal-400"
                    }`}
                  >
                    #{idx + 1} ({r.width}×{r.height})
                  </button>
                );
              })}
            </div>
          )}
        </div>
      ) : null}

      {/* Main Viewport */}
      <div
        ref={viewportRef}
        onMouseDown={handlePanMouseDown}
        onMouseMove={handlePanMouseMove}
        onMouseUp={stopPanning}
        onMouseLeave={stopPanning}
        className={`mx-auto flex-1 w-full max-w-7xl overflow-auto rounded-b-xl border-x border-b border-slate-200 bg-slate-900/95 p-4 ${
          canPan ? (isPanning ? "cursor-grabbing select-none" : "cursor-grab") : ""
        }`}
        onClick={(e) => e.stopPropagation()}
      >
        {mode === "single" ? (
          activeSingleImage && !singleFailed ? (
            <div
              className={`flex min-h-full w-full ${
                zoomMode === "fit" ? "items-center justify-center" : "items-start justify-center"
              }`}
            >
              <div
                className="relative inline-block align-top shadow-2xl"
                style={
                  zoomMode === "custom" && singleDims
                    ? {
                        width: `${Math.max(120, Math.round((singleDims.width * zoomPercent) / 100))}px`,
                      }
                    : undefined
                }
              >
                <img
                  src={activeSingleImage.src}
                  alt={activeSingleImage.label}
                  draggable={false}
                  onLoad={(e) => {
                    const w = e.currentTarget.naturalWidth;
                    const h = e.currentTarget.naturalHeight;
                    if (w > 0 && h > 0) setSingleDims({ width: w, height: h });
                  }}
                  onError={() => setSingleFailed(true)}
                  className={
                    zoomMode === "fit"
                      ? "block max-h-[calc(100vh-14rem)] max-w-full w-auto h-auto rounded border border-slate-700 bg-white select-none"
                      : "block w-full h-auto rounded border border-slate-700 bg-white select-none"
                  }
                />
                {showBoxes && singleDims && validRegions.length > 0 && (
                  <svg
                    viewBox={`0 0 ${singleDims.width} ${singleDims.height}`}
                    preserveAspectRatio="none"
                    className="pointer-events-none absolute inset-0 h-full w-full overflow-hidden rounded"
                  >
                    {validRegions.map((r, i) => {
                      const rx = Math.max(0, r.x * singleCoordScale);
                      const ry = Math.max(0, r.y * singleCoordScale);
                      const rw = Math.max(1, r.width * singleCoordScale);
                      const rh = Math.max(1, r.height * singleCoordScale);
                      const isSelected = selectedRegionIndex === i;
                      const baseStroke = Math.max(2, Math.round(singleDims.width / 420));
                      const labelFont = Math.max(13, Math.round(singleDims.width / 82));
                      const badgeW = Math.max(26, Math.round(labelFont * 1.9));
                      const badgeH = Math.max(18, Math.round(labelFont * 1.3));
                      const labelX = Math.min(singleDims.width - badgeW - 2, rx);
                      const labelY = ry >= badgeH + 2 ? ry - badgeH - 2 : ry + 2;
                      return (
                        <g key={i}>
                          <rect
                            x={rx}
                            y={ry}
                            width={rw}
                            height={rh}
                            fill={
                              isSelected
                                ? "rgba(13, 148, 136, 0.24)"
                                : selectedRegionIndex !== null
                                  ? "rgba(239, 68, 68, 0.06)"
                                  : "rgba(239, 68, 68, 0.14)"
                            }
                            stroke={isSelected ? "#14b8a6" : "#ef4444"}
                            strokeWidth={isSelected ? baseStroke * 1.6 : baseStroke}
                            strokeDasharray={
                              isSelected || selectedRegionIndex === null ? undefined : "6 4"
                            }
                            style={{ pointerEvents: "all", cursor: "pointer" }}
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedRegionIndex(isSelected ? null : i);
                            }}
                          />
                          <g
                            style={{ pointerEvents: "all", cursor: "pointer" }}
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedRegionIndex(isSelected ? null : i);
                            }}
                          >
                            <rect
                              x={labelX}
                              y={labelY}
                              width={badgeW}
                              height={badgeH}
                              rx={4}
                              fill={isSelected ? "#0d9488" : "#dc2626"}
                            />
                            <text
                              x={labelX + badgeW / 2}
                              y={labelY + badgeH * 0.72}
                              textAnchor="middle"
                              fontSize={labelFont}
                              fontWeight="700"
                              fill="#ffffff"
                            >
                              #{i + 1}
                            </text>
                          </g>
                        </g>
                      );
                    })}
                  </svg>
                )}
              </div>
            </div>
          ) : (
            <div className="flex h-full flex-col items-center justify-center text-xs text-slate-300">
              <ImageIcon className="mb-2 h-8 w-8 text-slate-500" />
              Selected screenshot is unavailable.
            </div>
          )
        ) : mode === "overlay" && beforeUrl && afterUrl ? (
          <div className="mx-auto max-w-5xl space-y-3 rounded-xl border border-slate-200 bg-white p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-slate-800">
                Before / After Overlay ({overlayOpacity}% After)
              </span>
              <input
                type="range"
                min={0}
                max={100}
                value={overlayOpacity}
                onChange={(e) => setOverlayOpacity(Number(e.target.value))}
                className="w-48 accent-teal-600"
              />
            </div>
            <div
              className="relative mx-auto overflow-auto rounded-lg border border-slate-200 bg-slate-100"
              style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
            >
              <div className="relative inline-block w-full align-top">
                <img
                  src={beforeUrl}
                  alt="Before Screenshot"
                  onLoad={(e) => {
                    const w = e.currentTarget.naturalWidth;
                    const h = e.currentTarget.naturalHeight;
                    if (w > 0 && h > 0) setOverlayDims({ width: w, height: h });
                  }}
                  className="block h-auto w-full select-none"
                />
                <img
                  src={afterUrl}
                  alt="After Screenshot"
                  style={{ opacity: overlayOpacity / 100 }}
                  className="absolute inset-0 block h-full w-full object-contain object-top select-none"
                />
                {showBoxes && overlayDims && validRegions.length > 0 && (
                  <svg
                    viewBox={`0 0 ${overlayDims.width} ${overlayDims.height}`}
                    preserveAspectRatio="none"
                    className="pointer-events-none absolute inset-0 h-full w-full overflow-hidden"
                  >
                    {validRegions.map((r, i) => {
                      const isSelected = selectedRegionIndex === i;
                      const strokeW = Math.max(2, Math.round(overlayDims.width / 420));
                      return (
                        <rect
                          key={i}
                          x={r.x}
                          y={r.y}
                          width={r.width}
                          height={r.height}
                          fill={isSelected ? "rgba(13, 148, 136, 0.24)" : "rgba(239, 68, 68, 0.14)"}
                          stroke={isSelected ? "#0d9488" : "#dc2626"}
                          strokeWidth={isSelected ? strokeW * 1.6 : strokeW}
                          style={{ pointerEvents: "all", cursor: "pointer" }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedRegionIndex(isSelected ? null : i);
                          }}
                        />
                      );
                    })}
                  </svg>
                )}
              </div>
            </div>
          </div>
        ) : (
          <div
            className="grid gap-4 lg:grid-cols-3"
            style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
          >
            <SafeEvidenceImage
              title="Before Screenshot"
              src={beforeUrl}
              regions={validRegions}
              showBoxes={showBoxes}
              selectedRegionIndex={selectedRegionIndex}
              onSelectRegion={setSelectedRegionIndex}
              coordinateReferenceWidth={refWidth}
              onImageDimensions={setBeforeDims}
              previewHeightClass="max-h-[70vh]"
              unavailableText="Before screenshot unavailable."
              onZoom={() => {
                setActiveImageKey("before");
                setMode("single");
              }}
            />
            <SafeEvidenceImage
              title="After Screenshot"
              src={afterUrl}
              regions={validRegions}
              showBoxes={showBoxes}
              selectedRegionIndex={selectedRegionIndex}
              onSelectRegion={setSelectedRegionIndex}
              coordinateReferenceWidth={refWidth}
              previewHeightClass="max-h-[70vh]"
              unavailableText="After screenshot unavailable for minor diff-only events."
              onZoom={() => {
                setActiveImageKey("after");
                setMode("single");
              }}
            />
            <SafeEvidenceImage
              title="Visual Difference"
              src={diffUrl}
              regions={validRegions}
              showBoxes={showBoxes}
              selectedRegionIndex={selectedRegionIndex}
              onSelectRegion={setSelectedRegionIndex}
              coordinateReferenceWidth={refWidth}
              onImageDimensions={setDiffDims}
              previewHeightClass="max-h-[70vh]"
              unavailableText="Difference image unavailable."
              onZoom={() => {
                setActiveImageKey("diff");
                setMode("single");
              }}
            />
          </div>
        )}
      </div>

      {/* Selected Region Footer Info */}
      {selectedRegion && selectedRegionIndex !== null && (
        <div
          className="mx-auto mt-1 flex w-full max-w-7xl flex-wrap items-center justify-between gap-2 rounded-lg border border-teal-500/40 bg-slate-900 px-4 py-2 text-[11px] text-slate-100"
          onClick={(e) => e.stopPropagation()}
        >
          <span>
            <strong className="text-teal-300">Region #{selectedRegionIndex + 1}</strong> (
            {selectedRegion.region_type}) · x={selectedRegion.x}, y={selectedRegion.y},{" "}
            {selectedRegion.width}×{selectedRegion.height}px ·{" "}
            {(selectedRegion.change_ratio * 100).toFixed(1)}% area changed
            {selectedRegion.ocr_text ? ` · OCR: “${selectedRegion.ocr_text}”` : ""}
          </span>
          <button
            type="button"
            onClick={() => setSelectedRegionIndex(null)}
            className="rounded border border-slate-700 px-2 py-0.5 text-[10px] text-slate-300 hover:bg-slate-800"
          >
            Clear selection
          </button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Clear Database Confirmation Modal
// ---------------------------------------------------------------------------

export function ClearDatabaseModal({
  open,
  clearing,
  error,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  clearing: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: () => Promise<void> | void;
}) {
  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !clearing) {
        onCancel();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, clearing, onCancel]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="clear-database-dialog-title"
      onClick={() => {
        if (!clearing) onCancel();
      }}
    >
      <div
        className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-rose-50 text-rose-600">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div className="min-w-0 flex-1">
            <h2
              id="clear-database-dialog-title"
              className="text-sm font-semibold text-slate-900"
            >
              Clear Database
            </h2>
            <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
              All registered websites, discovered pages, scan history, initial baselines,
              comparison history, change detection events, and associated screenshot and evidence
              files will be permanently deleted.
            </p>
            <p className="mt-2 text-[11px] font-medium text-slate-500">
              The database schema and application configuration will remain intact. This action
              cannot be undone.
            </p>
          </div>
        </div>

        {error && (
          <div className="mt-3 flex items-start gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" />
            <span>{error}</span>
          </div>
        )}

        <div className="mt-5 flex items-center justify-end gap-2">
          <button
            type="button"
            disabled={clearing}
            onClick={onCancel}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={clearing}
            onClick={() => void onConfirm()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white shadow-sm hover:bg-rose-500 disabled:opacity-60"
          >
            {clearing ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Clearing…
              </>
            ) : (
              <>
                <Trash2 className="h-3.5 w-3.5" />
                Confirm Clear
              </>
            )}
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main Panel: Selected Scan Details + Filter Tabs + Scan Summary + Screenshots
// ---------------------------------------------------------------------------

export function ScanDetailsPanel({
  scan,
  pages,
  loading,
  hasSites = true,
  onOpenLightbox,
}: {
  scan: ScanRunRecord | null;
  pages: ScanPageResultRecord[];
  loading: boolean;
  hasSites?: boolean;
  onOpenLightbox: (
    page: ScanPageResultRecord,
    initialMode?: LightboxMode,
    initialImage?: EvidenceImageKey,
    initialRegionIndex?: number | null
  ) => void;
}) {
  const [resultTab, setResultTab] = useState<ResultTab>("differences");
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>("all");
  const [searchText, setSearchText] = useState("");
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});

  useEffect(() => {
    setResultTab("differences");
    setCategoryFilter("all");
    setSearchText("");
    setExpandedIds({});
  }, [scan?.scan_id]);

  const counts = useMemo(() => {
    let changed = 0;
    let unchanged = 0;
    let failed = 0;
    for (const p of pages) {
      if (p.result_status === "changed") changed += 1;
      else if (p.result_status === "failed") failed += 1;
      else unchanged += 1;
    }
    return {
      differences: changed,
      all: pages.length,
      changed,
      unchanged,
      failed,
    };
  }, [pages]);

  const filteredPages = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return pages.filter((p) => {
      if (resultTab === "differences" || resultTab === "changed") {
        if (p.result_status !== "changed") return false;
      } else if (resultTab === "unchanged") {
        if (p.result_status !== "unchanged" && p.result_status !== "baseline") return false;
      } else if (resultTab === "failed") {
        if (p.result_status !== "failed") return false;
      }

      if (categoryFilter !== "all") {
        if (!p.category_flags[categoryFilter]) return false;
      }

      if (q) {
        const matches =
          p.url.toLowerCase().includes(q) || (p.title || "").toLowerCase().includes(q);
        if (!matches) return false;
      }
      return true;
    });
  }, [pages, resultTab, categoryFilter, searchText]);

  const screenshotPages = useMemo(
    () =>
      pages.filter(
        (p) =>
          p.result_status === "changed" &&
          (p.before_screenshot_url || p.after_screenshot_url || p.diff_screenshot_url)
      ),
    [pages]
  );

  if (!scan) {
    return (
      <div className="rounded-xl border border-slate-200 bg-white p-10 text-center shadow-sm">
        <Globe className="mx-auto h-9 w-9 text-teal-600/80" />
        <h2 className="mt-3 text-base font-semibold text-slate-900">
          {hasSites ? "Ready to Scan a Website" : "No Websites Registered"}
        </h2>
        <p className="mx-auto mt-1 max-w-md text-xs text-slate-500">
          {hasSites ? (
            <>
              Enter a website URL in <strong>New Scan</strong> on the left to crawl pages, compare
              against baselines or prior scans, and inspect visual and content differences.
            </>
          ) : (
            <>
              Register a website by entering its URL in <strong>New Scan</strong> on the left and
              clicking <strong>Start Scan</strong> to capture an initial baseline and begin
              monitoring.
            </>
          )}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Selected Scan Details Header */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold text-slate-900">Scan #{scan.scan_number}</h2>
              <ScanRunStatusBadge scan={scan} />
            </div>
            <p className="mt-0.5 truncate text-xs font-medium text-teal-700" title={scan.url}>
              {scan.url}
            </p>
          </div>
          <div className="flex items-center gap-3 text-[11px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <Clock className="h-3.5 w-3.5" />
              Started {formatDateTime(scan.started_at)}
            </span>
            {scan.completed_at && (
              <span>· Completed {formatDateTime(scan.completed_at)}</span>
            )}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 border-t border-slate-100 pt-3 text-xs sm:grid-cols-4">
          {scan.baseline_description === "Initial baseline created" ||
            (!scan.previous_captured_at && scan.changed_count === 0 && scan.status !== "failed") ? (
            <>
              <div className="rounded-lg bg-slate-50 px-3 py-2">
                <span className="block text-[10px] uppercase text-slate-500">Comparison</span>
                <span className="mt-0.5 block font-medium text-slate-800">Not available</span>
              </div>
              <div className="rounded-lg bg-sky-50/70 px-3 py-2">
                <span className="block text-[10px] uppercase text-sky-700">Status</span>
                <span className="mt-0.5 block font-medium text-sky-900">Initial baseline created</span>
              </div>
            </>
          ) : (
            <>
              <div className="rounded-lg bg-slate-50 px-3 py-2">
                <span className="block text-[10px] uppercase text-slate-500">Compared with</span>
                <span className="mt-0.5 block font-medium text-slate-800">
                  {scan.previous_scan_number
                    ? `Scan #${scan.previous_scan_number}`
                    : scan.baseline_description || "Previous successful capture"}
                </span>
              </div>
              <div className="rounded-lg bg-slate-50 px-3 py-2">
                <span className="block text-[10px] uppercase text-slate-500">Previous Capture</span>
                <span className="mt-0.5 block font-medium text-slate-800">
                  {formatDateTime(scan.previous_captured_at)}
                </span>
              </div>
            </>
          )}
          <div className="rounded-lg bg-slate-50 px-3 py-2">
            <span className="block text-[10px] uppercase text-slate-500">Current Capture</span>
            <span className="mt-0.5 block font-medium text-slate-800">
              {formatDateTime(scan.current_captured_at || scan.completed_at || scan.started_at)}
            </span>
          </div>
          <div className="rounded-lg bg-amber-50/70 px-3 py-2">
            <span className="block text-[10px] uppercase text-amber-700">
              Pages Scanned / Changed
            </span>
            <span className="mt-0.5 block font-semibold text-amber-900">
              {scan.pages_scanned} / {scan.changed_count} changed
              {scan.failed_count > 0 ? ` · ${scan.failed_count} failed` : ""}
            </span>
          </div>
        </div>

        {scan.status === "running" && (
          <div className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-900">
            <Loader2 className="h-4 w-4 animate-spin text-sky-600" />
            <span>
              Scanning pages and running comparisons… ({scan.pages_scanned} page
              {scan.pages_scanned === 1 ? "" : "s"} completed so far)
            </span>
          </div>
        )}

        {scan.status === "failed" && scan.error_details && (
          <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            <span>{scan.error_details}</span>
          </div>
        )}
      </section>

      {/* Compact Filter Tabs + Search + Category Filter */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            {(
              [
                { id: "differences", label: "Differences", count: counts.differences },
                { id: "all", label: "All Pages", count: counts.all },
                { id: "changed", label: "Changed", count: counts.changed },
                { id: "unchanged", label: "No Change", count: counts.unchanged },
                { id: "failed", label: "Failed", count: counts.failed },
              ] as const
            ).map((tab) => {
              const active = resultTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setResultTab(tab.id)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${active
                    ? "bg-teal-600 text-white shadow-sm"
                    : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                    }`}
                >
                  <span>{tab.label}</span>
                  <span
                    className={`rounded-full px-1.5 py-0.2 text-[10px] font-semibold ${active ? "bg-teal-500 text-white" : "bg-white text-slate-700"
                      }`}
                  >
                    {tab.count}
                  </span>
                </button>
              );
            })}
          </div>

          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
            <input
              type="text"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder="Search page title or URL…"
              className="w-full rounded-lg border border-slate-300 bg-white py-1.5 pl-8 pr-3 text-xs text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none"
            />
          </div>
        </div>

        {/* Category Filter Pills */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2.5 text-[11px]">
          <span className="mr-1 font-medium text-slate-500">Category:</span>
          {(
            [
              { id: "all", label: "All Categories" },
              { id: "text", label: "Text" },
              { id: "html", label: "HTML / Structure" },
              { id: "css_visual", label: "CSS / Visual" },
              { id: "image", label: "Images" },
              { id: "api", label: "API / Data" },
            ] as const
          ).map((cat) => (
            <button
              key={cat.id}
              type="button"
              onClick={() => setCategoryFilter(cat.id)}
              className={`rounded-full px-2.5 py-0.5 font-medium transition ${categoryFilter === cat.id
                ? "bg-slate-800 text-white"
                : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
            >
              {cat.label}
            </button>
          ))}
        </div>
      </section>

      {/* Scan Summary (Page-by-Page Expandable Cards) */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-teal-600" />
            <h3 className="text-sm font-semibold text-slate-900">
              Scan Summary ({filteredPages.length})
            </h3>
          </div>
          {loading && <Loader2 className="h-4 w-4 animate-spin text-slate-400" />}
        </div>

        {filteredPages.length === 0 ? (
          <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-500 shadow-sm">
            {resultTab === "differences" && scan.status === "completed" && counts.changed === 0 ? (
              <div className="space-y-1">
                <CheckCircle2 className="mx-auto h-6 w-6 text-emerald-600" />
                <p className="font-medium text-slate-800">No differences detected in this scan.</p>
                <p>
                  Switch to <strong>All Pages</strong> to inspect every scanned page or snapshot
                  history.
                </p>
              </div>
            ) : (
              <p>No pages match the selected filter.</p>
            )}
          </div>
        ) : (
          <div className="space-y-2.5">
            {filteredPages.map((p) => {
              const expanded = Boolean(expandedIds[p.result_id]);
              return (
                <article
                  key={p.result_id}
                  className={`rounded-xl border bg-white p-4 shadow-sm transition ${p.result_status === "changed"
                    ? "border-amber-200 ring-1 ring-amber-100"
                    : p.result_status === "failed"
                      ? "border-rose-200"
                      : "border-slate-200"
                    }`}
                >
                  <div
                    onClick={() =>
                      setExpandedIds((prev) => ({ ...prev, [p.result_id]: !prev[p.result_id] }))
                    }
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        setExpandedIds((prev) => ({
                          ...prev,
                          [p.result_id]: !prev[p.result_id],
                        }));
                      }
                    }}
                    className="flex cursor-pointer flex-wrap items-start justify-between gap-3"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h4 className="truncate text-sm font-semibold text-slate-900">
                          {p.title || "(Untitled Page)"}
                        </h4>
                        <PageResultBadge status={p.result_status} />
                        {p.result_status === "changed" && <SeverityBadge severity={p.severity} />}
                      </div>
                      <p className="mt-0.5 truncate text-xs text-slate-500" title={p.url}>
                        {p.url}
                      </p>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                        <span>Detected: {formatDateTime(p.detected_at)}</span>
                        <span>·</span>
                        <span>Evidence: {formatEvidenceAvailability(p)}</span>
                      </div>

                      {p.result_status === "failed" && p.error_details && (
                        <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs text-rose-800">
                          Failure reason: {p.error_details}
                        </p>
                      )}

                      {scan.include_summary && p.result_status !== "failed" && p.summary_lines.length > 0 && (
                        <ul className="mt-2 list-disc space-y-0.5 pl-4 text-xs text-slate-700">
                          {p.summary_lines.slice(0, 4).map((line, idx) => (
                            <li key={idx}>{line}</li>
                          ))}
                        </ul>
                      )}

                      {p.result_status === "changed" && (
                        <div className="mt-2 flex flex-wrap gap-1.5 text-[10px] font-medium">
                          {p.category_flags.text && (
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-700">
                              Text
                            </span>
                          )}
                          {p.category_flags.html && (
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-700">
                              HTML / Structure
                            </span>
                          )}
                          {p.category_flags.image && (
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-700">
                              Images
                            </span>
                          )}
                          {p.category_flags.css_visual && (
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-700">
                              CSS / Visual
                            </span>
                          )}
                          {p.category_flags.api && (
                            <span className="rounded bg-sky-50 px-2 py-0.5 text-sky-700">
                              API / Data
                            </span>
                          )}
                        </div>
                      )}
                    </div>

                    <div className="flex shrink-0 flex-col items-end gap-1.5 text-right">
                      <div className="flex items-center gap-2 text-[11px] text-slate-600">
                        <span>
                          <strong>{p.content_change_count}</strong> content
                        </span>
                        <span>·</span>
                        <span>
                          <strong>{p.visual_change_count}</strong> visual
                        </span>
                      </div>
                      <span className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-teal-700 hover:bg-teal-50">
                        {expanded ? (
                          <>
                            <ChevronDown className="h-3.5 w-3.5" />
                            Hide Details
                          </>
                        ) : (
                          <>
                            <ChevronRight className="h-3.5 w-3.5" />
                            Inspect Details
                          </>
                        )}
                      </span>
                    </div>
                  </div>

                  {expanded && (
                    <DetailedChangeViewer
                      page={p}
                      includeScreenshots={scan.include_screenshots}
                      onOpenLightbox={onOpenLightbox}
                    />
                  )}
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* Highlighted Screenshots Section (Below Scan Summary) */}
      {scan.include_screenshots && screenshotPages.length > 0 && (
        <section className="space-y-3 pt-1">
          <div className="flex items-center gap-2">
            <Camera className="h-4 w-4 text-teal-600" />
            <h3 className="text-sm font-semibold text-slate-900">
              Highlighted Screenshots ({screenshotPages.length})
            </h3>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            {screenshotPages.map((p) => {
              const beforeUrl = resolveMonitorAssetUrl(p.before_screenshot_url);
              const afterUrl = resolveMonitorAssetUrl(p.after_screenshot_url);
              return (
                <div
                  key={`shot-${p.result_id}`}
                  onClick={() => onOpenLightbox(p, "side-by-side")}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") onOpenLightbox(p, "side-by-side");
                  }}
                  className="cursor-pointer rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm transition hover:border-teal-400"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="truncate text-xs font-semibold text-slate-900">
                        {p.title || p.url}
                      </p>
                      <p className="truncate text-[11px] text-slate-500">{p.url}</p>
                    </div>
                    <PageResultBadge status={p.result_status} />
                  </div>
                  <p className="mt-1.5 text-[11px] text-slate-600">
                    {p.content_change_count} content change(s) · {p.visual_change_count} visual
                    difference(s)
                  </p>
                  <div className="mt-2.5 grid grid-cols-2 gap-2">
                    <SafeEvidenceImage
                      title="Before"
                      src={beforeUrl}
                      unavailableText="Unavailable"
                      onZoom={() => onOpenLightbox(p, "single", "before", null)}
                    />
                    <SafeEvidenceImage
                      title={afterUrl ? "After" : "Difference"}
                      src={afterUrl || resolveMonitorAssetUrl(p.diff_screenshot_url)}
                      unavailableText="Diff only"
                      onZoom={() =>
                        onOpenLightbox(p, "single", afterUrl ? "after" : "diff", null)
                      }
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Discovered Pages Inventory Panel (Category + Status Filters + Pagination)
// ---------------------------------------------------------------------------

const PAGE_CATEGORIES: PageCategory[] = [
  "Homepage",
  "Category Page",
  "Product Page",
  "Search Page",
  "Content Page",
  "Blog Page",
  "Landing Page",
  "Other / Unknown",
];

const MONITORING_STATUSES: PageMonitoringStatus[] = [
  "discovered",
  "pending",
  "monitored",
  "failed",
  "disabled",
];

export function DiscoveredPagesPanel({
  pages,
  total,
  loading,
  categoryFilter,
  statusFilter,
  search,
  offset,
  limit,
  onChangeCategory,
  onChangeStatus,
  onChangeSearch,
  onChangeOffset,
}: {
  pages: PageOverviewRecord[];
  total: number;
  loading: boolean;
  categoryFilter: PageCategory | "";
  statusFilter: PageMonitoringStatus | "";
  search: string;
  offset: number;
  limit: number;
  onChangeCategory: (value: PageCategory | "") => void;
  onChangeStatus: (value: PageMonitoringStatus | "") => void;
  onChangeSearch: (value: string) => void;
  onChangeOffset: (nextOffset: number) => void;
}) {
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const currentPage = Math.floor(offset / limit) + 1;

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Layers className="h-4 w-4 text-teal-600" />
          <h3 className="text-sm font-semibold text-slate-900">
            Discovered Pages Inventory ({total})
          </h3>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <select
            value={categoryFilter}
            onChange={(e) => onChangeCategory(e.target.value as PageCategory | "")}
            aria-label="Filter by page category"
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700"
          >
            <option value="">All Categories</option>
            {PAGE_CATEGORIES.map((cat) => (
              <option key={cat} value={cat}>
                {cat}
              </option>
            ))}
          </select>
          <select
            value={statusFilter}
            onChange={(e) => onChangeStatus(e.target.value as PageMonitoringStatus | "")}
            aria-label="Filter by monitoring status"
            className="rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700"
          >
            <option value="">All Statuses</option>
            {MONITORING_STATUSES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
          <input
            type="text"
            value={search}
            onChange={(e) => onChangeSearch(e.target.value)}
            placeholder="Filter URL or title…"
            className="w-44 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none"
          />
        </div>
      </div>

      {loading && pages.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-6 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading discovered pages…
        </div>
      ) : pages.length === 0 ? (
        <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-center text-xs text-slate-500">
          No discovered pages match the current filter.
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-slate-200">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
              <tr>
                <th className="px-3 py-2 font-medium">Page</th>
                <th className="px-3 py-2 font-medium">Category</th>
                <th className="px-3 py-2 font-medium">Source</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-3 py-2 font-medium">Last Scan</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {pages.map((p) => (
                <tr key={p.page_id} className="hover:bg-slate-50/70">
                  <td className="max-w-[260px] px-3 py-2">
                    <p className="truncate font-medium text-slate-900" title={p.title || p.url}>
                      {p.title || p.url}
                    </p>
                    <p className="truncate text-[11px] text-slate-500" title={p.url}>
                      {p.url}
                    </p>
                    {(p.last_scan_error || p.error_details) && (
                      <p className="mt-0.5 truncate text-[10px] text-rose-600" title={p.last_scan_error || p.error_details || ""}>
                        {p.last_scan_error || p.error_details}
                      </p>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2">
                    <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-medium text-slate-700">
                      {p.page_category || "Other / Unknown"}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-[11px] text-slate-600">
                    {p.discovery_source || "internal_link"}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        p.monitoring_status === "monitored"
                          ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                          : p.monitoring_status === "failed"
                            ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                            : p.monitoring_status === "pending"
                              ? "bg-sky-50 text-sky-700 ring-1 ring-sky-200"
                              : "bg-slate-100 text-slate-700"
                      }`}
                    >
                      {p.monitoring_status || p.discovery_status}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-[11px] text-slate-500">
                    {formatDateTime(p.last_successful_scan_at || p.last_checked_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {total > limit && (
        <div className="flex items-center justify-between pt-1 text-xs text-slate-600">
          <span>
            Page {currentPage} of {totalPages}
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={offset === 0}
              onClick={() => onChangeOffset(Math.max(0, offset - limit))}
              className="rounded border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"
            >
              Prev
            </button>
            <button
              type="button"
              disabled={offset + limit >= total}
              onClick={() => onChangeOffset(offset + limit)}
              className="rounded border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium hover:bg-slate-50 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
