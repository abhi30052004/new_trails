import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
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
  Loader2,
  Maximize2,
  Play,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  comparePageSnapshots,
  fetchEventComparison,
  fetchEventEvidence,
  fetchPageSnapshots,
  resolveMonitorAssetUrl,
  resolveSnapshotScreenshotUrl,
  restorePageBaseline,
} from "../api";
import type {
  ChangeEvidenceRecord,
  ChangedRegion,
  EventComparisonResponse,
  PageSnapshotSummary,
  RegisteredSite,
  ScanPageChangeDetail,
  ScanPageResultRecord,
  ScanRunRecord,
  ScanStartPayload,
  SnapshotComparisonResponse,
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

export function NewScanPanel({
  sites,
  submitting,
  error,
  resetKey = 0,
  onStartScan,
}: {
  sites: RegisteredSite[];
  submitting: boolean;
  error: string | null;
  resetKey?: number;
  onStartScan: (payload: ScanStartPayload) => Promise<void>;
}) {
  const [url, setUrl] = useState("");
  const [maxPages, setMaxPages] = useState(10);

  useEffect(() => {
    if (resetKey > 0) {
      setUrl("");
    }
  }, [resetKey]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = url.trim();
    if (!cleaned) return;
    await onStartScan({
      url: cleaned,
      max_pages: maxPages,
      include_summary: true,
      include_screenshots: true,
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

        <div>
          <label htmlFor="scan-max-pages" className="mb-1 block font-medium text-slate-700">
            Maximum pages to scan
          </label>
          <input
            id="scan-max-pages"
            type="number"
            min={1}
            max={200}
            value={maxPages}
            onChange={(e) => setMaxPages(Math.max(1, Math.min(200, Number(e.target.value) || 10)))}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-teal-500 focus:outline-none"
          />
        </div>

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
                    changed · {scan.pages_scanned} page{scan.pages_scanned === 1 ? "" : "s"}
                  </span>
                  <span className="truncate">{formatDateTime(scan.started_at)}</span>
                </div>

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

function SafeEvidenceImage({
  title,
  src,
  regions,
  showBoxes,
  viewportWidth,
  viewportHeight,
  unavailableText,
  onZoom,
}: {
  title: string;
  src: string | null;
  regions?: ChangedRegion[];
  showBoxes?: boolean;
  viewportWidth?: number;
  viewportHeight?: number;
  unavailableText: string;
  onZoom?: (src: string, title: string) => void;
}) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  return (
    <div className="flex flex-col rounded-lg border border-slate-200 bg-white overflow-hidden">
      <div className="flex items-center justify-between border-b border-slate-100 bg-slate-50 px-3 py-1.5 text-[11px] font-medium text-slate-700">
        <span>{title}</span>
        {src && !failed && onZoom && (
          <button
            type="button"
            onClick={() => onZoom(src, title)}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-200/70"
          >
            <Maximize2 className="h-3 w-3" />
            Zoom
          </button>
        )}
      </div>
      {!src || failed ? (
        <div className="flex h-40 flex-col items-center justify-center bg-slate-50 p-3 text-center text-[11px] text-slate-500">
          <ImageIcon className="mb-1.5 h-5 w-5 text-slate-300" />
          <span>{unavailableText}</span>
        </div>
      ) : (
        <div
          onClick={() => onZoom?.(src, title)}
          className="relative max-h-56 cursor-zoom-in overflow-auto bg-slate-100 p-1.5"
        >
          <div className="relative mx-auto w-full">
            <img
              src={src}
              alt={title}
              onError={() => setFailed(true)}
              className="block w-full rounded border border-slate-200 bg-white"
            />
            {showBoxes &&
              regions &&
              regions.length > 0 &&
              viewportWidth &&
              viewportHeight && (
                <svg
                  viewBox={`0 0 ${viewportWidth} ${viewportHeight}`}
                  preserveAspectRatio="none"
                  className="pointer-events-none absolute inset-0 h-full w-full"
                >
                  {regions.map((r, i) => (
                    <rect
                      key={i}
                      x={r.x}
                      y={r.y}
                      width={r.width}
                      height={r.height}
                      fill="rgba(239, 68, 68, 0.14)"
                      stroke="#dc2626"
                      strokeWidth={Math.max(2, Math.round(viewportWidth / 450))}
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
  onBaselineRestored,
}: {
  page: ScanPageResultRecord;
  includeScreenshots: boolean;
  onOpenLightbox: (page: ScanPageResultRecord, initialMode?: "side-by-side" | "overlay") => void;
  onBaselineRestored: () => Promise<void> | void;
}) {
  const [activeTab, setActiveTab] = useState<DetailTab>("summary");
  const [comparison, setComparison] = useState<EventComparisonResponse | null>(null);
  const [evidence, setEvidence] = useState<ChangeEvidenceRecord | null>(null);
  const [snapshots, setSnapshots] = useState<PageSnapshotSummary[]>([]);
  const [loadingExtra, setLoadingExtra] = useState(false);
  const [rawDomExpanded, setRawDomExpanded] = useState(false);

  // Snapshot history compare/restore state
  const [fromSnapId, setFromSnapId] = useState("");
  const [toSnapId, setToSnapId] = useState("");
  const [snapComp, setSnapComp] = useState<SnapshotComparisonResponse | null>(null);
  const [comparingSnaps, setComparingSnaps] = useState(false);
  const [restoringSnapId, setRestoringSnapId] = useState<string | null>(null);
  const [historyFeedback, setHistoryFeedback] = useState<string | null>(null);

  const loadExtra = useCallback(async () => {
    setLoadingExtra(true);
    try {
      const [compRes, evRes, snapsRes] = await Promise.all([
        page.event_id ? fetchEventComparison(page.event_id).catch(() => null) : Promise.resolve(null),
        page.event_id ? fetchEventEvidence(page.event_id).catch(() => null) : Promise.resolve(null),
        page.page_id ? fetchPageSnapshots(page.page_id, 50).catch(() => null) : Promise.resolve(null),
      ]);
      setComparison(compRes);
      setEvidence(evRes);
      if (snapsRes?.snapshots) {
        setSnapshots(snapsRes.snapshots);
        setToSnapId(snapsRes.snapshots[0]?.snapshot_id ?? "");
        setFromSnapId(
          snapsRes.snapshots[1]?.snapshot_id ?? snapsRes.snapshots[0]?.snapshot_id ?? ""
        );
      }
    } finally {
      setLoadingExtra(false);
    }
  }, [page.event_id, page.page_id]);

  useEffect(() => {
    void loadExtra();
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
      {activeTab === "screenshots" && (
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
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] text-slate-600">
                    Policy:{" "}
                    <strong>{page.screenshot_generation_status.replace(/_/g, " ")}</strong>
                  </span>
                  {(beforeUrl || afterUrl || diffUrl) && (
                    <button
                      type="button"
                      onClick={() => onOpenLightbox(page, "side-by-side")}
                      className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-teal-700 hover:bg-teal-50"
                    >
                      <Columns2 className="h-3.5 w-3.5" />
                      Open Full Comparison Viewer
                    </button>
                  )}
                </div>
                <div className="grid gap-3 sm:grid-cols-3">
                  <SafeEvidenceImage
                    title="Before Screenshot"
                    src={beforeUrl}
                    regions={evidence?.changed_regions}
                    showBoxes
                    viewportWidth={evidence?.viewport_width}
                    viewportHeight={evidence?.viewport_height}
                    unavailableText="Previous baseline screenshot unavailable."
                    onZoom={() => onOpenLightbox(page, "side-by-side")}
                  />
                  <SafeEvidenceImage
                    title="After Screenshot"
                    src={afterUrl}
                    regions={evidence?.changed_regions}
                    showBoxes
                    viewportWidth={evidence?.viewport_width}
                    viewportHeight={evidence?.viewport_height}
                    unavailableText={
                      page.screenshot_generation_status === "minor_diff_only"
                        ? "Minor change policy generated diff only (open Snapshot History for full snapshot)."
                        : "After screenshot unavailable."
                    }
                    onZoom={() => onOpenLightbox(page, "side-by-side")}
                  />
                  <SafeEvidenceImage
                    title="Highlighted Difference"
                    src={diffUrl}
                    unavailableText="Difference screenshot unavailable for this event."
                    onZoom={() => onOpenLightbox(page, "side-by-side")}
                  />
                </div>
              </div>
            )
          ) : snapShotUrl ? (
            <div className="max-w-md">
              <SafeEvidenceImage
                title={`Current Snapshot v${page.current_version_number ?? 1}`}
                src={snapShotUrl}
                unavailableText="Screenshot unavailable."
              />
            </div>
          ) : (
            <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-slate-500">
              No screenshots were generated because no meaningful change occurred (or the capture failed).
            </p>
          )}
        </div>
      )}

      {/* 8. Snapshot History */}
      {activeTab === "history" && (
        <div className="space-y-3 text-xs">
          {!page.page_id || snapshots.length === 0 ? (
            <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 px-3 py-4 text-slate-500">
              No stored snapshot history available for this page yet.
            </p>
          ) : (
            <>
              {historyFeedback && (
                <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-emerald-900">
                  {historyFeedback}
                </div>
              )}

              {snapshots.length >= 2 && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-2.5">
                  <span className="font-medium text-slate-700">Compare Versions:</span>
                  <select
                    value={fromSnapId}
                    onChange={(e) => setFromSnapId(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px]"
                  >
                    {snapshots.map((s) => (
                      <option key={s.snapshot_id} value={s.snapshot_id}>
                        v{s.version_number} ({formatDateTime(s.captured_at)})
                      </option>
                    ))}
                  </select>
                  <span className="text-slate-400">vs</span>
                  <select
                    value={toSnapId}
                    onChange={(e) => setToSnapId(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px]"
                  >
                    {snapshots.map((s) => (
                      <option key={s.snapshot_id} value={s.snapshot_id}>
                        v{s.version_number} ({formatDateTime(s.captured_at)})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={comparingSnaps || !fromSnapId || !toSnapId}
                    onClick={async () => {
                      if (!page.page_id) return;
                      setComparingSnaps(true);
                      try {
                        const res = await comparePageSnapshots(page.page_id, fromSnapId, toSnapId);
                        setSnapComp(res);
                      } finally {
                        setComparingSnaps(false);
                      }
                    }}
                    className="rounded bg-slate-800 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                  >
                    {comparingSnaps ? "Comparing…" : "Compare"}
                  </button>
                </div>
              )}

              {snapComp && (
                <div className="rounded-lg border border-teal-200 bg-teal-50/40 p-3 text-[11px] text-slate-800 space-y-1">
                  <p className="font-semibold">
                    Comparison v{snapComp.previous_version_number} → v
                    {snapComp.current_version_number}
                  </p>
                  <p>
                    Sections: +{snapComp.added_sections.length} added · -
                    {snapComp.removed_sections.length} removed · ~{snapComp.changed_sections.length}{" "}
                    modified · Entity changes: {snapComp.entity_changes.length} · API changes:{" "}
                    {snapComp.api_diff?.changes?.length ?? 0}
                  </p>
                </div>
              )}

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
                            Active Baseline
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
                      {!s.is_active_baseline && page.page_id && (
                        <button
                          type="button"
                          disabled={restoringSnapId === s.snapshot_id}
                          onClick={async () => {
                            if (!page.page_id) return;
                            setRestoringSnapId(s.snapshot_id);
                            try {
                              const res = await restorePageBaseline(page.page_id, s.snapshot_id);
                              setHistoryFeedback(
                                `Restored Snapshot v${res.restored_version_number} as active baseline.`
                              );
                              await loadExtra();
                              await onBaselineRestored();
                            } finally {
                              setRestoringSnapId(null);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[10px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                        >
                          <RotateCcw className="h-3 w-3" />
                          {restoringSnapId === s.snapshot_id ? "Restoring…" : "Set Baseline"}
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Highlighted Screenshot Lightbox Modal
// ---------------------------------------------------------------------------

export function ScreenshotLightboxModal({
  page,
  initialMode = "side-by-side",
  onClose,
}: {
  page: ScanPageResultRecord | null;
  initialMode?: "side-by-side" | "overlay";
  onClose: () => void;
}) {
  const [mode, setMode] = useState<"side-by-side" | "overlay">(initialMode);
  const [overlayOpacity, setOverlayOpacity] = useState(50);
  const [showBoxes, setShowBoxes] = useState(true);
  const [zoom, setZoom] = useState(100);
  const [evidence, setEvidence] = useState<ChangeEvidenceRecord | null>(null);

  useEffect(() => {
    setMode(initialMode);
    setZoom(100);
    if (!page?.event_id) {
      setEvidence(null);
      return;
    }
    fetchEventEvidence(page.event_id)
      .then(setEvidence)
      .catch(() => setEvidence(null));
  }, [page, initialMode]);

  if (!page) return null;
  const beforeUrl = resolveMonitorAssetUrl(page.before_screenshot_url);
  const afterUrl = resolveMonitorAssetUrl(page.after_screenshot_url);
  const diffUrl = resolveMonitorAssetUrl(page.diff_screenshot_url);

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col bg-slate-900/80 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-3 rounded-t-xl border border-slate-200 bg-white px-4 py-3"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="min-w-0">
          <h3 className="truncate text-sm font-semibold text-slate-900">
            {page.title || page.url} — Screenshot Evidence
          </h3>
          <p className="truncate text-[11px] text-slate-500">
            {page.content_change_count} content change(s) · {page.visual_change_count} visual
            difference(s)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {beforeUrl && afterUrl && (
            <div className="flex rounded-lg border border-slate-200 bg-slate-50 p-0.5">
              <button
                type="button"
                onClick={() => setMode("side-by-side")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${mode === "side-by-side" ? "bg-teal-600 text-white" : "text-slate-600"
                  }`}
              >
                Side-by-Side
              </button>
              <button
                type="button"
                onClick={() => setMode("overlay")}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${mode === "overlay" ? "bg-teal-600 text-white" : "text-slate-600"
                  }`}
              >
                Overlay
              </button>
            </div>
          )}
          <button
            type="button"
            onClick={() => setShowBoxes((v) => !v)}
            className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium ${showBoxes ? "border-teal-500 bg-teal-50 text-teal-800" : "border-slate-200 text-slate-600"
              }`}
          >
            {showBoxes ? "Highlights On" : "Highlights Off"}
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(50, z - 25))}
            className="rounded border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <span className="w-10 text-center text-[11px] font-medium text-slate-700">{zoom}%</span>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(200, z + 25))}
            className="rounded border border-slate-200 p-1.5 text-slate-600 hover:bg-slate-50"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            aria-label="Close modal"
            onClick={onClose}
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
        {mode === "overlay" && beforeUrl && afterUrl ? (
          <div className="mx-auto max-w-4xl space-y-3 rounded-xl border border-slate-200 bg-white p-4">
            <div className="flex items-center justify-between text-xs">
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
            <div className="relative mx-auto overflow-hidden rounded-lg border border-slate-200">
              <img src={beforeUrl} alt="Before Screenshot" className="block w-full" />
              <img
                src={afterUrl}
                alt="After Screenshot"
                style={{ opacity: overlayOpacity / 100 }}
                className="absolute inset-0 block h-full w-full object-cover"
              />
            </div>
          </div>
        ) : (
          <div className="grid gap-4 lg:grid-cols-3" style={{ width: `${zoom}%`, minWidth: "100%" }}>
            <SafeEvidenceImage
              title="Before Screenshot"
              src={beforeUrl}
              regions={evidence?.changed_regions}
              showBoxes={showBoxes}
              viewportWidth={evidence?.viewport_width}
              viewportHeight={evidence?.viewport_height}
              unavailableText="Before screenshot unavailable."
            />
            <SafeEvidenceImage
              title="After Screenshot"
              src={afterUrl}
              regions={evidence?.changed_regions}
              showBoxes={showBoxes}
              viewportWidth={evidence?.viewport_width}
              viewportHeight={evidence?.viewport_height}
              unavailableText="After screenshot unavailable for minor diff-only events."
            />
            <SafeEvidenceImage
              title="Visual Difference"
              src={diffUrl}
              unavailableText="Difference image unavailable."
            />
          </div>
        )}
      </div>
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
  onRefreshScan,
}: {
  scan: ScanRunRecord | null;
  pages: ScanPageResultRecord[];
  loading: boolean;
  hasSites?: boolean;
  onOpenLightbox: (page: ScanPageResultRecord, initialMode?: "side-by-side" | "overlay") => void;
  onRefreshScan: () => Promise<void> | void;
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
                  {scan.baseline_description || "Previous successful capture"}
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
                      onBaselineRestored={onRefreshScan}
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
                    />
                    <SafeEvidenceImage
                      title="After"
                      src={afterUrl || resolveMonitorAssetUrl(p.diff_screenshot_url)}
                      unavailableText="Diff only"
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
