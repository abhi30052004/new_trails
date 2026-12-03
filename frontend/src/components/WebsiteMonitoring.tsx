import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Eye,
  GitCompare,
  Layers,
  Loader2,
  PauseCircle,
  Play,
  PlayCircle,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  ApiError,
  createMonitorTarget,
  deleteMonitorTarget,
  fetchMonitorChecks,
  fetchMonitorTargets,
  fetchMonitorVersions,
  fetchPagesOverview,
  resolveMonitorScreenshotUrl,
  runMonitorCheck,
} from "../api";
import type {
  ChangedRegion,
  MonitorCheckRecord,
  MonitorCheckStatus,
  MonitorIntervalPreset,
  MonitorTarget,
  MonitorVersionRecord,
  PageOverviewRecord,
} from "../types";

const INTERVAL_OPTIONS: { value: MonitorIntervalPreset; label: string }[] = [
  { value: "custom", label: "Custom (40s default)" },
  { value: "15m", label: "15 minutes" },
  { value: "1h", label: "1 hour" },
  { value: "1d", label: "1 day" },
];

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function formatInterval(seconds: number): string {
  if (seconds < 60) return `Every ${seconds}s`;
  if (seconds % 3600 === 0) return `Every ${seconds / 3600}h`;
  if (seconds % 60 === 0) return `Every ${seconds / 60}m`;
  return `Every ${seconds}s`;
}

function CheckStatusBadge({ status }: { status?: MonitorCheckStatus | null }) {
  if (!status) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600 ring-1 ring-slate-200">
        <Clock className="h-3 w-3" />
        Pending
      </span>
    );
  }
  if (status === "changed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-amber-200">
        <Activity className="h-3 w-3" />
        Changed
      </span>
    );
  }
  if (status === "baseline_saved" || status === "unchanged") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700 ring-1 ring-emerald-200">
        <CheckCircle2 className="h-3 w-3" />
        {status === "baseline_saved" ? "Baseline" : "Unchanged"}
      </span>
    );
  }
  if (status === "blocked") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-orange-50 px-2.5 py-0.5 text-xs font-medium text-orange-700 ring-1 ring-orange-200">
        <ShieldAlert className="h-3 w-3" />
        Blocked
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700 ring-1 ring-rose-200">
      <XCircle className="h-3 w-3" />
      Failed
    </span>
  );
}

function VersionImageFrame({
  version,
  label,
  regions,
  showBoxes,
}: {
  version: MonitorVersionRecord;
  label: string;
  regions: ChangedRegion[];
  showBoxes: boolean;
}) {
  const [failed, setFailed] = useState(false);
  const src = resolveMonitorScreenshotUrl(version);

  useEffect(() => {
    setFailed(false);
  }, [version.version_id]);

  const width = Math.max(1, version.screenshot_width || 1440);
  const height = Math.max(1, version.screenshot_height || 900);

  return (
    <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-semibold text-slate-900">
          {label}: v{version.version_number}
          {version.is_baseline ? " (Baseline)" : ""}
        </span>
        <span className="text-slate-500">
          {version.screenshot_width}×{version.screenshot_height} · {formatDate(version.captured_at)}
        </span>
      </div>
      <div className="relative overflow-hidden rounded-lg border border-slate-200 bg-white">
        {!failed ? (
          <img
            src={src}
            alt={`${label} v${version.version_number}`}
            onError={() => setFailed(true)}
            className="block w-full object-contain"
          />
        ) : (
          <div className="flex flex-col items-center justify-center gap-1.5 p-8 text-center text-xs text-slate-500">
            <Eye className="h-5 w-5 text-slate-400" />
            <span>Screenshot image unavailable.</span>
          </div>
        )}
        {showBoxes && regions.length > 0 && (
          <svg
            viewBox={`0 0 ${width} ${height}`}
            preserveAspectRatio="none"
            className="pointer-events-none absolute inset-0 h-full w-full"
          >
            {regions.map((reg, idx) => (
              <rect
                key={`${reg.x}-${reg.y}-${idx}`}
                x={reg.x}
                y={reg.y}
                width={reg.width}
                height={reg.height}
                fill="rgba(245, 158, 11, 0.14)"
                stroke="#d97706"
                strokeWidth={Math.max(2, Math.round(width / 360))}
              />
            ))}
          </svg>
        )}
      </div>
    </div>
  );
}

export default function WebsiteMonitoring({
  initialTargetId,
  onOpenSnapshots,
  onOpenEvents,
}: {
  initialTargetId?: string | null;
  onOpenSnapshots?: (pageId: string) => void;
  onOpenEvents?: (pageId: string) => void;
}) {
  const [targets, setTargets] = useState<MonitorTarget[]>([]);
  const [pagesOverview, setPagesOverview] = useState<PageOverviewRecord[]>([]);
  const [latestCheckByTarget, setLatestCheckByTarget] = useState<
    Record<string, MonitorCheckRecord | null>
  >({});
  const [loading, setLoading] = useState(true);
  const [connectionError, setConnectionError] = useState<string | null>(null);

  // Add standalone target form
  const [urlInput, setUrlInput] = useState("");
  const [nameInput, setNameInput] = useState("");
  const [intervalPreset, setIntervalPreset] = useState<MonitorIntervalPreset>("custom");
  const [customSeconds, setCustomSeconds] = useState(40);
  const [isCreating, setIsCreating] = useState(false);
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string } | null>(null);

  const [runningCheckId, setRunningCheckId] = useState<string | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const [selectedTargetId, setSelectedTargetId] = useState<string | null>(initialTargetId ?? null);
  const [checks, setChecks] = useState<MonitorCheckRecord[]>([]);
  const [versions, setVersions] = useState<MonitorVersionRecord[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [detailTab, setDetailTab] = useState<"checks" | "versions" | "compare">("checks");
  const [beforeVersionId, setBeforeVersionId] = useState("");
  const [afterVersionId, setAfterVersionId] = useState("");
  const [showRegionBoxes, setShowRegionBoxes] = useState(true);

  useEffect(() => {
    if (initialTargetId) {
      setSelectedTargetId(initialTargetId);
    }
  }, [initialTargetId]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setConnectionError(null);
    try {
      const [targetsRes, pagesRes] = await Promise.all([
        fetchMonitorTargets(),
        fetchPagesOverview({ limit: 200, offset: 0 }).catch(() => ({
          total: 0,
          limit: 200,
          offset: 0,
          pages: [],
        })),
      ]);
      setTargets(targetsRes.targets);
      setPagesOverview(pagesRes.pages);

      const latestEntries = await Promise.all(
        targetsRes.targets.slice(0, 40).map(async (t) => {
          try {
            const c = await fetchMonitorChecks(t.target_id, 1);
            return [t.target_id, c.checks[0] ?? null] as const;
          } catch {
            return [t.target_id, null] as const;
          }
        })
      );
      setLatestCheckByTarget(Object.fromEntries(latestEntries));

      setSelectedTargetId((prev) => {
        if (prev && targetsRes.targets.some((t) => t.target_id === prev)) return prev;
        return targetsRes.targets[0]?.target_id ?? null;
      });
    } catch (err) {
      const msg =
        err instanceof ApiError && err.status === 404
          ? "Monitoring API endpoints returned 404."
          : err instanceof Error
            ? err.message
            : "Unable to reach the monitoring API.";
      setConnectionError(msg);
      setTargets([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const loadTargetDetails = useCallback(async (targetId: string) => {
    setLoadingDetail(true);
    try {
      const [checksRes, versionsRes] = await Promise.all([
        fetchMonitorChecks(targetId, 50),
        fetchMonitorVersions(targetId, 50),
      ]);
      setChecks(checksRes.checks);
      setVersions(versionsRes.versions);
      if (versionsRes.versions.length > 0) {
        const newest = versionsRes.versions[0];
        const prev = versionsRes.versions[1] ?? newest;
        setAfterVersionId(newest.version_id);
        setBeforeVersionId(prev.version_id);
      } else {
        setAfterVersionId("");
        setBeforeVersionId("");
      }
    } catch {
      setChecks([]);
      setVersions([]);
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    if (selectedTargetId) {
      void loadTargetDetails(selectedTargetId);
    } else {
      setChecks([]);
      setVersions([]);
    }
  }, [selectedTargetId, loadTargetDetails]);

  const pageByTargetId = useMemo(() => {
    const map: Record<string, PageOverviewRecord> = {};
    for (const p of pagesOverview) {
      if (p.monitor_target_id) map[p.monitor_target_id] = p;
    }
    return map;
  }, [pagesOverview]);

  const selectedTarget = useMemo(
    () => targets.find((t) => t.target_id === selectedTargetId) ?? null,
    [targets, selectedTargetId]
  );

  const selectedPage = selectedTarget ? pageByTargetId[selectedTarget.target_id] ?? null : null;

  const handleCreateTarget = async (e: FormEvent) => {
    e.preventDefault();
    if (!urlInput.trim()) return;
    setIsCreating(true);
    setFeedback(null);
    try {
      const created = await createMonitorTarget({
        url: urlInput.trim(),
        name: nameInput.trim() || undefined,
        interval_preset: intervalPreset,
        custom_interval_seconds:
          intervalPreset === "custom" ? Math.max(1, Number(customSeconds) || 40) : undefined,
      });
      setUrlInput("");
      setNameInput("");
      await loadData();
      setSelectedTargetId(created.target_id);
      setFeedback({ type: "success", message: `Added monitor target '${created.name}'.` });
    } catch (err) {
      setFeedback({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to add monitoring target.",
      });
    } finally {
      setIsCreating(false);
    }
  };

  const handleRunCheck = async (targetId: string) => {
    setRunningCheckId(targetId);
    setFeedback(null);
    try {
      const result = await runMonitorCheck(targetId);
      setLatestCheckByTarget((prev) => ({ ...prev, [targetId]: result }));
      await loadData();
      setSelectedTargetId(targetId);
      await loadTargetDetails(targetId);
      setFeedback({
        type: result.status === "failed" || result.status === "blocked" ? "error" : "success",
        message: `Check completed with status '${result.status}'.`,
      });
    } catch (err) {
      setFeedback({
        type: "error",
        message: err instanceof Error ? err.message : "Check failed.",
      });
    } finally {
      setRunningCheckId(null);
    }
  };

  const handleToggleEnabled = async (target: MonitorTarget) => {
    setTogglingId(target.target_id);
    try {
      await createMonitorTarget({
        target_id: target.target_id,
        url: target.url,
        name: target.name,
        interval_preset: target.interval_preset,
        custom_interval_seconds:
          target.interval_preset === "custom" ? target.interval_seconds : undefined,
        viewport_width: target.viewport_width,
        viewport_height: target.viewport_height,
        timeout_ms: target.timeout_ms,
        wait_after_load_ms: target.wait_after_load_ms,
        disable_animations: target.disable_animations,
        scroll_to_load: target.scroll_to_load,
        confirm_noise: target.confirm_noise,
        noise_confirm_delay_ms: target.noise_confirm_delay_ms,
        allow_private_urls: target.allow_private_urls,
        enabled: !target.enabled,
      });
      await loadData();
    } catch (err) {
      setFeedback({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to toggle target.",
      });
    } finally {
      setTogglingId(null);
    }
  };

  const handleDeleteTarget = async (targetId: string) => {
    setDeletingId(targetId);
    try {
      await deleteMonitorTarget(targetId);
      if (selectedTargetId === targetId) setSelectedTargetId(null);
      await loadData();
    } catch (err) {
      setFeedback({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to delete target.",
      });
    } finally {
      setDeletingId(null);
    }
  };

  const beforeVersion = useMemo(
    () => versions.find((v) => v.version_id === beforeVersionId) ?? null,
    [versions, beforeVersionId]
  );
  const afterVersion = useMemo(
    () => versions.find((v) => v.version_id === afterVersionId) ?? null,
    [versions, afterVersionId]
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Page Monitoring</h2>
          <p className="text-sm text-slate-500">
            Independent page monitoring intervals, latest hashes, snapshot/event counts, and check history.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadData()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {connectionError && (
        <div className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
          <span>{connectionError}</span>
        </div>
      )}

      {/* Add Direct Monitoring Target */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h3 className="text-sm font-semibold text-slate-900">Add Direct Page Target</h3>
        <form onSubmit={handleCreateTarget} className="mt-3 grid gap-3 sm:grid-cols-12">
          <div className="sm:col-span-5">
            <input
              type="url"
              required
              value={urlInput}
              onChange={(e) => setUrlInput(e.target.value)}
              placeholder="https://example.com/pricing"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
            />
          </div>
          <div className="sm:col-span-3">
            <input
              type="text"
              value={nameInput}
              onChange={(e) => setNameInput(e.target.value)}
              placeholder="Display name (optional)"
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900"
            />
          </div>
          <div className="sm:col-span-2">
            <select
              value={intervalPreset}
              onChange={(e) => setIntervalPreset(e.target.value as MonitorIntervalPreset)}
              className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
            >
              {INTERVAL_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          {intervalPreset === "custom" && (
            <div className="sm:col-span-1">
              <input
                type="number"
                min={1}
                value={customSeconds}
                onChange={(e) => setCustomSeconds(Math.max(1, Number(e.target.value) || 40))}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-900"
                title="Custom interval in seconds"
              />
            </div>
          )}
          <div className={intervalPreset === "custom" ? "sm:col-span-1" : "sm:col-span-2"}>
            <button
              type="submit"
              disabled={isCreating}
              className="inline-flex w-full items-center justify-center gap-1 rounded-lg bg-teal-600 px-3 py-2 text-xs font-medium text-white hover:bg-teal-500 disabled:opacity-60"
            >
              {isCreating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
              Add
            </button>
          </div>
        </form>
        {feedback && (
          <p
            className={`mt-2.5 text-xs ${
              feedback.type === "success" ? "text-emerald-700" : "text-rose-700"
            }`}
          >
            {feedback.message}
          </p>
        )}
      </section>

      {/* Monitored Pages Table */}
      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
              <tr>
                <th className="px-4 py-3 font-medium">Page URL &amp; Title</th>
                <th className="px-4 py-3 font-medium">Parent Website</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Interval</th>
                <th className="px-4 py-3 font-medium">Last Checked</th>
                <th className="px-4 py-3 font-medium">Last Change</th>
                <th className="px-4 py-3 font-medium">Latest Hash</th>
                <th className="px-4 py-3 font-medium">Snapshots / Events</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {targets.length === 0 ? (
                <tr>
                  <td colSpan={9} className="px-4 py-10 text-center text-slate-500">
                    {loading ? "Loading monitored pages…" : "No monitoring targets registered yet."}
                  </td>
                </tr>
              ) : (
                targets.map((t) => {
                  const pageInfo = pageByTargetId[t.target_id];
                  const latestChk = latestCheckByTarget[t.target_id];
                  const isSelected = t.target_id === selectedTargetId;
                  return (
                    <tr
                      key={t.target_id}
                      onClick={() => setSelectedTargetId(t.target_id)}
                      className={`cursor-pointer transition ${
                        isSelected ? "bg-teal-50/50" : "hover:bg-slate-50"
                      }`}
                    >
                      <td className="max-w-[230px] px-4 py-3">
                        <p className="truncate font-medium text-slate-900">
                          {pageInfo?.title || t.name}
                        </p>
                        <p className="truncate text-[11px] text-slate-500">{t.url}</p>
                      </td>
                      <td className="px-4 py-3 text-slate-700">
                        {pageInfo?.site_name || t.domain}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-col gap-1">
                          <CheckStatusBadge status={latestChk?.status ?? pageInfo?.last_check_status} />
                          <span className="text-[10px] text-slate-400">
                            {t.enabled ? "Active" : "Paused"}
                          </span>
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-slate-600">
                        {formatInterval(t.interval_seconds)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-slate-500">
                        {formatDate(t.last_checked_at)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-slate-500">
                        {formatDate(pageInfo?.last_event_at)}
                      </td>
                      <td className="px-4 py-3 font-mono text-[11px] text-slate-600">
                        {pageInfo?.latest_page_hash ? `${pageInfo.latest_page_hash.slice(0, 12)}…` : "—"}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-slate-700">
                        {pageInfo?.snapshot_count ?? t.latest_version} snap · {pageInfo?.event_count ?? 0} evt
                      </td>
                      <td
                        className="whitespace-nowrap px-4 py-3 text-right space-x-1.5"
                        onClick={(e) => e.stopPropagation()}
                      >
                        <button
                          type="button"
                          disabled={runningCheckId === t.target_id}
                          onClick={() => void handleRunCheck(t.target_id)}
                          className="inline-flex items-center gap-1 rounded border border-teal-200 bg-teal-50 px-2 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                        >
                          {runningCheckId === t.target_id ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <Play className="h-3 w-3" />
                          )}
                          Check
                        </button>
                        <button
                          type="button"
                          disabled={togglingId === t.target_id}
                          onClick={() => void handleToggleEnabled(t)}
                          className="inline-flex items-center rounded border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50"
                          title={t.enabled ? "Pause target" : "Resume target"}
                        >
                          {t.enabled ? <PauseCircle className="h-3.5 w-3.5" /> : <PlayCircle className="h-3.5 w-3.5" />}
                        </button>
                        <button
                          type="button"
                          disabled={deletingId === t.target_id}
                          onClick={() => void handleDeleteTarget(t.target_id)}
                          className="inline-flex items-center rounded border border-slate-200 bg-white p-1 text-rose-600 hover:bg-rose-50"
                          title="Delete target"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Selected Page / Target History Inspector */}
      {selectedTarget && (
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                Inspecting: {selectedPage?.title || selectedTarget.name}
              </h3>
              <p className="text-xs text-slate-500">{selectedTarget.url}</p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {onOpenSnapshots && (
                <button
                  type="button"
                  onClick={() => onOpenSnapshots(selectedPage?.page_id ?? selectedTarget.target_id)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-sky-700 hover:bg-sky-50"
                >
                  <Layers className="h-3.5 w-3.5" />
                  Snapshot Explorer
                </button>
              )}
              {onOpenEvents && (
                <button
                  type="button"
                  onClick={() => onOpenEvents(selectedPage?.page_id ?? selectedTarget.target_id)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-amber-700 hover:bg-amber-50"
                >
                  <Activity className="h-3.5 w-3.5" />
                  Page Events
                </button>
              )}
            </div>
          </div>

          <div className="flex gap-2">
            {(
              [
                { id: "checks", label: `Check History (${checks.length})` },
                { id: "versions", label: `Saved Versions (${versions.length})` },
                { id: "compare", label: "Version Compare" },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setDetailTab(t.id)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  detailTab === t.id
                    ? "bg-teal-600 text-white"
                    : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {loadingDetail ? (
            <div className="flex items-center gap-2 py-6 text-xs text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading history…
            </div>
          ) : detailTab === "checks" ? (
            checks.length === 0 ? (
              <p className="py-4 text-xs text-slate-500">No checks recorded yet.</p>
            ) : (
              <div className="max-h-72 overflow-y-auto rounded-lg border border-slate-200">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-slate-50 text-slate-600">
                    <tr className="border-b border-slate-200">
                      <th className="px-3 py-2 font-medium">Checked At</th>
                      <th className="px-3 py-2 font-medium">Status</th>
                      <th className="px-3 py-2 font-medium">Tier 1</th>
                      <th className="px-3 py-2 font-medium">Duration</th>
                      <th className="px-3 py-2 font-medium">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {checks.map((c) => (
                      <tr key={c.check_id}>
                        <td className="px-3 py-2 text-slate-700">{formatDate(c.checked_at)}</td>
                        <td className="px-3 py-2">
                          <CheckStatusBadge status={c.status} />
                        </td>
                        <td className="px-3 py-2 text-slate-600">{c.tier1_decision ?? "—"}</td>
                        <td className="px-3 py-2 text-slate-600">{c.duration_seconds.toFixed(2)}s</td>
                        <td className="max-w-[280px] truncate px-3 py-2 text-slate-500">
                          {c.error_details || (c.change_classifications.length ? c.change_classifications.join(", ") : "OK")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          ) : detailTab === "versions" ? (
            versions.length === 0 ? (
              <p className="py-4 text-xs text-slate-500">No saved monitor versions yet.</p>
            ) : (
              <div className="space-y-2">
                {versions.map((v) => (
                  <div
                    key={v.version_id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 px-3.5 py-2.5 text-xs"
                  >
                    <div>
                      <span className="font-semibold text-slate-900">
                        v{v.version_number} {v.is_baseline ? "(Baseline)" : ""}
                      </span>
                      <span className="ml-2 text-slate-500">{formatDate(v.captured_at)}</span>
                    </div>
                    <div className="flex items-center gap-2 text-slate-600">
                      <span>
                        {v.screenshot_width}×{v.screenshot_height}
                      </span>
                      <span className="font-mono text-[11px] text-slate-400">
                        DOM: {v.fingerprints.dom_content_hash.slice(0, 10)}…
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )
          ) : versions.length === 0 ? (
            <p className="py-4 text-xs text-slate-500">Need at least one saved version to compare.</p>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-3 text-xs">
                <label className="flex items-center gap-1.5 text-slate-600">
                  Before:
                  <select
                    value={beforeVersionId}
                    onChange={(e) => setBeforeVersionId(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-slate-900"
                  >
                    {versions.map((v) => (
                      <option key={v.version_id} value={v.version_id}>
                        v{v.version_number}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="flex items-center gap-1.5 text-slate-600">
                  After:
                  <select
                    value={afterVersionId}
                    onChange={(e) => setAfterVersionId(e.target.value)}
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-slate-900"
                  >
                    {versions.map((v) => (
                      <option key={v.version_id} value={v.version_id}>
                        v{v.version_number}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  onClick={() => setShowRegionBoxes((b) => !b)}
                  className="inline-flex items-center gap-1 rounded border border-slate-200 px-2.5 py-1 text-slate-700 hover:bg-slate-50"
                >
                  <GitCompare className="h-3.5 w-3.5" />
                  {showRegionBoxes ? "Hide Region Boxes" : "Show Region Boxes"}
                </button>
              </div>
              <div className="grid gap-4 md:grid-cols-2">
                {beforeVersion && (
                  <VersionImageFrame
                    version={beforeVersion}
                    label="Before"
                    regions={afterVersion?.changed_regions ?? []}
                    showBoxes={showRegionBoxes}
                  />
                )}
                {afterVersion && (
                  <VersionImageFrame
                    version={afterVersion}
                    label="After"
                    regions={afterVersion.changed_regions}
                    showBoxes={showRegionBoxes}
                  />
                )}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
