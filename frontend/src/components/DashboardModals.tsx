import { FormEvent, useEffect, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Camera,
  CheckCircle2,
  Database,
  Globe,
  Loader2,
  ShieldAlert,
  Trash2,
  X,
} from "lucide-react";
import {
  ApiError,
  capturePageSnapshot,
  clearMonitoringData,
  fetchPagesOverview,
  fetchSiteDiscoveryStatus,
  registerSite,
  startSiteDiscovery,
} from "../api";
import type {
  ManualSnapshotCaptureResponse,
  MonitoringClearResponse,
  PageOverviewRecord,
  RegisteredSite,
  SiteDiscoveryStatus,
} from "../types";

// ---------------------------------------------------------------------------
// Shared Delete Confirmation Modal
// ---------------------------------------------------------------------------

export function DeleteConfirmModal({
  open,
  title,
  subjectLabel,
  consequences,
  confirmLabel,
  loading,
  error,
  onConfirm,
  onClose,
}: {
  open: boolean;
  title: string;
  subjectLabel: string;
  consequences: string[];
  confirmLabel: string;
  loading: boolean;
  error: string | null;
  onConfirm: () => Promise<void> | void;
  onClose: () => void;
}) {
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-sm"
      onClick={() => !loading && onClose()}
    >
      <div
        className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-rose-50 text-rose-600">
              <Trash2 className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
              <p className="text-xs text-slate-500 break-all">{subjectLabel}</p>
            </div>
          </div>
          <button
            type="button"
            disabled={loading}
            onClick={onClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 rounded-lg border border-rose-200 bg-rose-50/70 p-3 text-xs text-rose-900">
          <p className="font-semibold">The following monitoring data will be permanently deleted:</p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-rose-800">
            {consequences.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
          <p className="mt-2 text-[11px] text-rose-700">
            The separate on-demand capture database (executions.db) is never modified.
          </p>
        </div>

        {error && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            disabled={loading}
            onClick={onClose}
            className="rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => void onConfirm()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-60"
          >
            {loading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Register Website & Auto-Discovery Modal
// ---------------------------------------------------------------------------

export function RegisterWebsiteModal({
  open,
  onClose,
  onCompleted,
}: {
  open: boolean;
  onClose: () => void;
  onCompleted: (site: RegisteredSite) => Promise<void> | void;
}) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [maxPages, setMaxPages] = useState(25);
  const [intervalSeconds, setIntervalSeconds] = useState(40);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [createdSite, setCreatedSite] = useState<RegisteredSite | null>(null);
  const [discoveryStatus, setDiscoveryStatus] = useState<SiteDiscoveryStatus | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
  }, [open]);

  if (!open) return null;

  const resetAndClose = () => {
    setUrl("");
    setName("");
    setMaxPages(25);
    setIntervalSeconds(40);
    setSubmitting(false);
    setError(null);
    setCreatedSite(null);
    setDiscoveryStatus(null);
    onClose();
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    setSubmitting(true);
    setError(null);
    setDiscoveryStatus(null);

    try {
      const site = await registerSite({
        url: url.trim(),
        name: name.trim() || undefined,
        max_pages: maxPages,
        monitor_interval_seconds: intervalSeconds,
      });
      setCreatedSite(site);

      let latest = await startSiteDiscovery(site.site_id, {
        max_pages: maxPages,
        monitor_interval_seconds: intervalSeconds,
        register_for_monitoring: true,
        background: true,
      });
      setDiscoveryStatus(latest);

      const started = Date.now();
      while (latest.status === "discovering" && Date.now() - started < 90000) {
        await new Promise((r) => setTimeout(r, 900));
        latest = await fetchSiteDiscoveryStatus(site.site_id);
        setDiscoveryStatus(latest);
      }

      await onCompleted(site);
    } catch (err) {
      const msg =
        err instanceof ApiError && err.status === 409
          ? `${err.message} Duplicate websites are not permitted.`
          : err instanceof Error
            ? err.message
            : "Failed to register website.";
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const isDiscovering = discoveryStatus?.status === "discovering";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-sm"
      onClick={() => !submitting && resetAndClose()}
    >
      <div
        className="w-full max-w-lg rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-teal-50 text-teal-600">
              <Globe className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">Register Website</h3>
              <p className="text-xs text-slate-500">
                Register a base URL and automatically crawl internal pages for monitoring.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={resetAndClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-700">Website URL</label>
            <input
              type="url"
              required
              disabled={submitting}
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
            />
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-slate-700">
              Website Name (optional)
            </label>
            <input
              type="text"
              disabled={submitting}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Demo Store"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-700">
                Maximum Pages to Discover
              </label>
              <input
                type="number"
                min={1}
                max={200}
                disabled={submitting}
                value={maxPages}
                onChange={(e) =>
                  setMaxPages(Math.max(1, Math.min(200, Number(e.target.value) || 25)))
                }
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-700">
                Monitoring Interval (seconds)
              </label>
              <input
                type="number"
                min={1}
                disabled={submitting}
                value={intervalSeconds}
                onChange={(e) => setIntervalSeconds(Math.max(1, Number(e.target.value) || 40))}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-500 focus:outline-none"
              />
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
              <span>{error}</span>
            </div>
          )}

          {discoveryStatus && createdSite && (
            <div
              className={`rounded-lg border p-3 text-xs ${
                discoveryStatus.status === "failed"
                  ? "border-rose-200 bg-rose-50 text-rose-900"
                  : discoveryStatus.status === "completed"
                    ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                    : "border-sky-200 bg-sky-50 text-sky-900"
              }`}
            >
              <div className="flex items-center justify-between gap-2 font-semibold">
                <span className="flex items-center gap-1.5">
                  {isDiscovering ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <CheckCircle2 className="h-3.5 w-3.5" />
                  )}
                  {createdSite.name} — {discoveryStatus.status}
                </span>
                <span>
                  {discoveryStatus.pages_discovered} discovered · {discoveryStatus.pages_failed} failed
                </span>
              </div>
              {discoveryStatus.error_details && (
                <p className="mt-1 text-[11px]">{discoveryStatus.error_details}</p>
              )}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={submitting}
              onClick={resetAndClose}
              className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {discoveryStatus?.status === "completed" ? "Done" : "Cancel"}
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-4 py-2 text-xs font-medium text-white shadow-sm hover:bg-teal-500 disabled:opacity-60"
            >
              {submitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Globe className="h-3.5 w-3.5" />
              )}
              {submitting ? "Registering & Crawling…" : "Register & Discover"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Capture Snapshot Modal (reuses Playwright monitor/snapshot pipeline)
// ---------------------------------------------------------------------------

export function CaptureSnapshotModal({
  open,
  sites,
  initialSiteId,
  initialPageId,
  onClose,
  onCaptured,
  onInspectPage,
  onCompareEvent,
}: {
  open: boolean;
  sites: RegisteredSite[];
  initialSiteId?: string | null;
  initialPageId?: string | null;
  onClose: () => void;
  onCaptured: () => Promise<void> | void;
  onInspectPage: (pageId: string) => void;
  onCompareEvent: (eventId: string) => void;
}) {
  const [siteId, setSiteId] = useState(initialSiteId ?? "");
  const [pages, setPages] = useState<PageOverviewRecord[]>([]);
  const [pageId, setPageId] = useState(initialPageId ?? "");
  const [loadingPages, setLoadingPages] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [result, setResult] = useState<ManualSnapshotCaptureResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setResult(null);
    setError(null);
    if (initialSiteId !== undefined) setSiteId(initialSiteId ?? "");
    if (initialPageId !== undefined) setPageId(initialPageId ?? "");
  }, [open, initialSiteId, initialPageId]);

  useEffect(() => {
    if (!open) return;
    setLoadingPages(true);
    fetchPagesOverview({
      site_id: siteId || undefined,
      limit: 200,
      offset: 0,
    })
      .then((res) => {
        setPages(res.pages);
        if (res.pages.length > 0 && !res.pages.some((p) => p.page_id === pageId)) {
          setPageId(res.pages[0].page_id);
        }
      })
      .catch(() => setPages([]))
      .finally(() => setLoadingPages(false));
  }, [open, siteId]);

  if (!open) return null;

  const handleCapture = async (e: FormEvent) => {
    e.preventDefault();
    if (!pageId) return;
    setCapturing(true);
    setError(null);
    try {
      const res = await capturePageSnapshot(pageId);
      setResult(res);
      await onCaptured();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to capture page snapshot.");
    } finally {
      setCapturing(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-sm"
      onClick={() => !capturing && onClose()}
    >
      <div
        className="w-full max-w-xl rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-sky-50 text-sky-600">
              <Camera className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">Capture Page Snapshot</h3>
              <p className="text-xs text-slate-500">
                Capture live DOM, hashes, entities, and full-page screenshot via Playwright. Saves a baseline or compares against the prior snapshot.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={capturing}
            onClick={onClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleCapture} className="mt-4 space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-700">
              Registered Website
            </label>
            <select
              value={siteId}
              disabled={capturing}
              onChange={(e) => {
                setSiteId(e.target.value);
                setPageId("");
                setResult(null);
              }}
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
            >
              <option value="">All Registered Websites</option>
              {sites.map((s) => (
                <option key={s.site_id} value={s.site_id}>
                  {s.name} ({s.domain})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-slate-700">
              Discovered Page
            </label>
            <select
              value={pageId}
              disabled={capturing || loadingPages || pages.length === 0}
              onChange={(e) => {
                setPageId(e.target.value);
                setResult(null);
              }}
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
            >
              {pages.length === 0 ? (
                <option value="">
                  {loadingPages ? "Loading pages…" : "No discovered pages available"}
                </option>
              ) : (
                pages.map((p) => (
                  <option key={p.page_id} value={p.page_id}>
                    {p.site_name} — {p.title || p.url} ({p.snapshot_count} snapshots)
                  </option>
                ))
              )}
            </select>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
              <span>{error}</span>
            </div>
          )}

          {result && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5 text-xs space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-900">
                  Capture Status:{" "}
                  <span className="text-teal-700">{result.capture_status}</span>
                </span>
                <span
                  className={`inline-flex rounded-full px-2.5 py-0.5 text-[11px] font-medium ring-1 ${
                    result.meaningful_changes_detected
                      ? "bg-amber-50 text-amber-800 ring-amber-200"
                      : "bg-emerald-50 text-emerald-700 ring-emerald-200"
                  }`}
                >
                  {result.meaningful_changes_detected
                    ? "Meaningful changes detected"
                    : "No meaningful change"}
                </span>
              </div>
              <dl className="grid gap-1.5 text-[11px] sm:grid-cols-2">
                <div>
                  <dt className="text-slate-500">Page URL</dt>
                  <dd className="truncate font-medium text-slate-800">{result.final_url}</dd>
                </div>
                <div>
                  <dt className="text-slate-500">Timestamp</dt>
                  <dd className="font-medium text-slate-800">
                    {new Date(result.captured_at).toLocaleString()}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Snapshot ID</dt>
                  <dd className="truncate font-mono text-slate-800">
                    {result.snapshot_id ?? "—"}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500">Page Hash</dt>
                  <dd className="truncate font-mono text-slate-800">
                    {result.page_hash ?? "—"}
                  </dd>
                </div>
              </dl>
              {result.error_details && (
                <p className="text-[11px] text-rose-700">{result.error_details}</p>
              )}
              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onInspectPage(result.page_id);
                  }}
                  className="rounded border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-sky-700 hover:bg-sky-50"
                >
                  Open Page View
                </button>
                {result.event_id && (
                  <button
                    type="button"
                    onClick={() => {
                      const evId = result.event_id!;
                      onClose();
                      onCompareEvent(evId);
                    }}
                    className="rounded border border-teal-200 bg-teal-50 px-2.5 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100"
                  >
                    Compare Change
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={capturing}
              onClick={onClose}
              className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              Close
            </button>
            <button
              type="submit"
              disabled={capturing || !pageId}
              className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-4 py-2 text-xs font-medium text-white shadow-sm hover:bg-teal-500 disabled:opacity-60"
            >
              {capturing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Camera className="h-3.5 w-3.5" />
              )}
              {capturing ? "Capturing Snapshot…" : "Capture Snapshot"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Clear Database Modal (with strong 2-step confirmation)
// ---------------------------------------------------------------------------

export function ClearDatabaseModal({
  open,
  sites,
  onClose,
  onCleared,
}: {
  open: boolean;
  sites: RegisteredSite[];
  onClose: () => void;
  onCleared: (result: MonitoringClearResponse) => Promise<void> | void;
}) {
  const [scope, setScope] = useState<"all" | "site">("all");
  const [selectedSiteId, setSelectedSiteId] = useState("");
  const [deleteRegisteredSites, setDeleteRegisteredSites] = useState(false);
  const [stepTwoConfirmed, setStepTwoConfirmed] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [result, setResult] = useState<MonitoringClearResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setStepTwoConfirmed(false);
    setResult(null);
    setError(null);
  }, [open]);

  useEffect(() => {
    if (!selectedSiteId && sites.length > 0) {
      setSelectedSiteId(sites[0].site_id);
    }
  }, [sites, selectedSiteId]);

  if (!open) return null;

  const selectedSite = sites.find((s) => s.site_id === selectedSiteId) ?? null;

  const handleClear = async () => {
    if (scope === "site" && !selectedSiteId) {
      setError("Please select a registered website to clear.");
      return;
    }
    setClearing(true);
    setError(null);
    try {
      const res = await clearMonitoringData({
        scope,
        site_id: scope === "site" ? selectedSiteId : undefined,
        delete_registered_sites: deleteRegisteredSites,
      });
      setResult(res);
      setStepTwoConfirmed(false);
      await onCleared(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to clear monitoring database.");
    } finally {
      setClearing(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-sm"
      onClick={() => !clearing && onClose()}
    >
      <div
        className="w-full max-w-lg rounded-xl border border-slate-200 bg-white p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-rose-50 text-rose-600">
              <Database className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">Clear Monitoring Database</h3>
              <p className="text-xs text-slate-500">
                Safely pause monitoring tasks and remove stored monitoring records &amp; files.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={clearing}
            onClick={onClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-3.5 text-xs">
          <div className="grid gap-2 sm:grid-cols-2">
            <button
              type="button"
              disabled={clearing}
              onClick={() => {
                setScope("all");
                setStepTwoConfirmed(false);
                setResult(null);
              }}
              className={`rounded-lg border p-3 text-left transition ${
                scope === "all"
                  ? "border-rose-500 bg-rose-50/60 text-rose-900"
                  : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              <p className="font-semibold">Clear All Monitoring Data</p>
              <p className="mt-0.5 text-[11px] opacity-80">
                Removes pages, snapshots, events, evidence, and monitoring files across all sites.
              </p>
            </button>

            <button
              type="button"
              disabled={clearing || sites.length === 0}
              onClick={() => {
                setScope("site");
                setStepTwoConfirmed(false);
                setResult(null);
              }}
              className={`rounded-lg border p-3 text-left transition ${
                scope === "site"
                  ? "border-rose-500 bg-rose-50/60 text-rose-900"
                  : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
              } disabled:opacity-50`}
            >
              <p className="font-semibold">Clear One Selected Website</p>
              <p className="mt-0.5 text-[11px] opacity-80">
                Clears only monitoring data and files belonging to a chosen site.
              </p>
            </button>
          </div>

          {scope === "site" && (
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-700">
                Target Website to Clear
              </label>
              <select
                value={selectedSiteId}
                disabled={clearing}
                onChange={(e) => {
                  setSelectedSiteId(e.target.value);
                  setStepTwoConfirmed(false);
                }}
                className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
              >
                {sites.map((s) => (
                  <option key={s.site_id} value={s.site_id}>
                    {s.name} ({s.base_url})
                  </option>
                ))}
              </select>
            </div>
          )}

          <label className="flex items-start gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
            <input
              type="checkbox"
              disabled={clearing}
              checked={deleteRegisteredSites}
              onChange={(e) => {
                setDeleteRegisteredSites(e.target.checked);
                setStepTwoConfirmed(false);
              }}
              className="mt-0.5 rounded border-slate-300 text-rose-600"
            />
            <span>
              Also delete registered website record{scope === "all" ? "s" : ""}. Leave unchecked to preserve website registrations and reset them for fresh discovery.
            </span>
          </label>

          <div className="rounded-lg border border-amber-200 bg-amber-50/80 p-3 text-amber-900">
            <div className="flex items-center gap-1.5 font-semibold">
              <ShieldAlert className="h-4 w-4 shrink-0 text-amber-600" />
              What will be removed:
            </div>
            <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-[11px] text-amber-800">
              <li>Discovered pages &amp; monitoring target schedules</li>
              <li>DOM snapshots &amp; normalized DOM archives</li>
              <li>Change events &amp; evidence metadata</li>
              <li>Stored before/after/diff PNG screenshots</li>
              {deleteRegisteredSites && (
                <li className="font-semibold text-rose-800">
                  Registered website configuration{scope === "all" ? "s" : ""}
                </li>
              )}
            </ul>
            <p className="mt-2 text-[11px] font-medium text-emerald-800">
              Preserved: On-demand Capture database (executions.db) and its capture screenshots remain untouched.
            </p>
          </div>

          {stepTwoConfirmed && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-300 bg-rose-50 p-3 text-rose-900">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
              <div>
                <p className="font-semibold">Second Confirmation Required</p>
                <p className="mt-0.5 text-[11px]">
                  This action cannot be undone. Confirm deletion for{" "}
                  <strong>
                    {scope === "all"
                      ? "all monitoring data"
                      : selectedSite
                        ? selectedSite.name
                        : "the selected website"}
                  </strong>
                  .
                </p>
              </div>
            </div>
          )}

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-800">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {result && (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-emerald-900">
              <p className="font-semibold">Monitoring data cleared successfully.</p>
              <p className="mt-1 text-[11px]">
                Removed {result.deleted_pages} page(s), {result.deleted_snapshots} snapshot(s),{" "}
                {result.deleted_events} event(s), {result.deleted_evidence} evidence record(s), and{" "}
                {result.deleted_artifact_dirs} artifact folder(s). Capture DB preserved:{" "}
                {result.capture_db_preserved ? "Yes" : "No"}.
              </p>
            </div>
          )}
        </div>

        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            disabled={clearing}
            onClick={onClose}
            className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            Close
          </button>
          {!stepTwoConfirmed ? (
            <button
              type="button"
              disabled={clearing || (scope === "site" && !selectedSiteId)}
              onClick={() => setStepTwoConfirmed(true)}
              className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-50"
            >
              Clear Monitoring Data…
            </button>
          ) : (
            <button
              type="button"
              disabled={clearing}
              onClick={() => void handleClear()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-rose-700 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-600 disabled:opacity-60"
            >
              {clearing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Trash2 className="h-3.5 w-3.5" />
              )}
              {clearing ? "Clearing…" : "Confirm Permanent Deletion"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
