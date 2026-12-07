import type {
  CaptureOptionsPayload,
  ChangeEvidenceRecord,
  ChangeEventListResponse,
  ChangeEventRecord,
  ClearExecutionsResponse,
  DashboardSummary,
  DeleteExecutionResponse,
  DiscoveredPagesResponse,
  EventSeverity,
  EventStatus,
  ExecutionRecord,
  ExecutionScreenshotsResponse,
  HealthResponse,
  JourneyPresetsResponse,
  JourneyRequestPayload,
  JourneyResponse,
  MonitorCheckRecord,
  MonitorChecksResponse,
  MonitorDeleteResponse,
  MonitorHealthResponse,
  MonitorTarget,
  MonitorTargetConfigPayload,
  MonitorTargetListResponse,
  MonitorVersionDetailResponse,
  MonitorVersionRecord,
  MonitorVersionsResponse,
  PageCategory,
  PageComponentsResponse,
  PageDiscoveryStatus,
  PageHashesResponse,
  PageMonitoringStatus,
  PageSnapshotRecord,
  PageSnapshotsHistoryResponse,
  PagesOverviewResponse,
  QueueJobStatus,
  RegisteredSite,
  ScanQueueSummaryResponse,
  SiteConfigUpdatePayload,
  SiteDiscoveryPayload,
  SiteDiscoveryStatus,
  SiteListResponse,
  SiteRegisterPayload,
  WebsitesResponse,
} from "./types";

const API_BASE = import.meta.env.VITE_API_BASE ?? "";
const MONITOR_API_BASE = import.meta.env.VITE_MONITOR_API_BASE ?? API_BASE;
const MONITOR_SCREENSHOT_BASE = import.meta.env.VITE_MONITOR_SCREENSHOT_BASE ?? "";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function requestJsonWithBase<T>(
  base: string,
  path: string,
  init?: RequestInit
): Promise<T> {
  const response = await fetch(`${base}${path}`, init);
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const data = (await response.json()) as { detail?: unknown };
      if (typeof data.detail === "string") {
        message = data.detail;
      } else if (Array.isArray(data.detail) && data.detail[0]?.msg) {
        message = String(data.detail[0].msg);
      }
    } catch {
      // keep default status message
    }
    throw new ApiError(message, response.status);
  }
  return (await response.json()) as T;
}

function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  return requestJsonWithBase<T>(API_BASE, path, init);
}

function requestMonitorJson<T>(path: string, init?: RequestInit): Promise<T> {
  return requestJsonWithBase<T>(MONITOR_API_BASE, path, init);
}

export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health");
}

export function fetchWebsites(): Promise<WebsitesResponse> {
  return requestJson<WebsitesResponse>("/api/websites");
}

export function fetchExecutions(limit = 50): Promise<ExecutionRecord[]> {
  return requestJson<ExecutionRecord[]>(`/api/executions?limit=${limit}`);
}

export function fetchExecutionScreenshots(
  executionId: string
): Promise<ExecutionScreenshotsResponse> {
  return requestJson<ExecutionScreenshotsResponse>(
    `/api/executions/${encodeURIComponent(executionId)}/screenshots`
  );
}

export async function captureWebsiteUrl(
  url: string,
  options?: CaptureOptionsPayload
): Promise<ExecutionRecord> {
  const data = await requestJson<{ executions: ExecutionRecord[] }>("/api/capture", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(options ? { url, options } : { url }),
  });
  return data.executions[0];
}

export function resolveApiUrl(path: string): string {
  return `${API_BASE}${path}`;
}

export function clearAllExecutions(): Promise<ClearExecutionsResponse> {
  return requestJson<ClearExecutionsResponse>("/api/executions", {
    method: "DELETE",
  });
}

export function deleteExecution(executionId: string): Promise<DeleteExecutionResponse> {
  return requestJson<DeleteExecutionResponse>(
    `/api/executions/${encodeURIComponent(executionId)}`,
    {
      method: "DELETE",
    }
  );
}

export function fetchJourneyPresets(): Promise<JourneyPresetsResponse> {
  return requestJson<JourneyPresetsResponse>("/api/journeys/presets");
}

export function runJourney(payload: JourneyRequestPayload): Promise<JourneyResponse> {
  return requestJson<JourneyResponse>("/api/journeys/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function createMonitorTarget(
  payload: MonitorTargetConfigPayload
): Promise<MonitorTarget> {
  return requestMonitorJson<MonitorTarget>("/api/monitor/targets", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchMonitorTargets(
  enabledOnly = false
): Promise<MonitorTargetListResponse> {
  const qs = enabledOnly ? "?enabled_only=true" : "";
  return requestMonitorJson<MonitorTargetListResponse>(`/api/monitor/targets${qs}`);
}

export function fetchMonitorTarget(targetId: string): Promise<MonitorTarget> {
  return requestMonitorJson<MonitorTarget>(
    `/api/monitor/targets/${encodeURIComponent(targetId)}`
  );
}

export function deleteMonitorTarget(targetId: string): Promise<MonitorDeleteResponse> {
  return requestMonitorJson<MonitorDeleteResponse>(
    `/api/monitor/targets/${encodeURIComponent(targetId)}`,
    { method: "DELETE" }
  );
}

export function runMonitorCheck(targetId: string): Promise<MonitorCheckRecord> {
  return requestMonitorJson<MonitorCheckRecord>(
    `/api/monitor/targets/${encodeURIComponent(targetId)}/check`,
    { method: "POST" }
  );
}

export function fetchMonitorChecks(
  targetId: string,
  limit = 50
): Promise<MonitorChecksResponse> {
  return requestMonitorJson<MonitorChecksResponse>(
    `/api/monitor/targets/${encodeURIComponent(targetId)}/checks?limit=${limit}`
  );
}

export function fetchMonitorVersions(
  targetId: string,
  limit = 50
): Promise<MonitorVersionsResponse> {
  return requestMonitorJson<MonitorVersionsResponse>(
    `/api/monitor/targets/${encodeURIComponent(targetId)}/versions?limit=${limit}`
  );
}

export function fetchMonitorVersionDetail(
  versionId: string
): Promise<MonitorVersionDetailResponse> {
  return requestMonitorJson<MonitorVersionDetailResponse>(
    `/api/monitor/versions/${encodeURIComponent(versionId)}`
  );
}

export function resolveMonitorScreenshotUrl(version: MonitorVersionRecord): string {
  if (MONITOR_SCREENSHOT_BASE) {
    const base = MONITOR_SCREENSHOT_BASE.replace(/\/+$/, "");
    const rel = version.screenshot_path.replace(/^\/+/, "");
    return `${base}/${rel}`;
  }
  return `${MONITOR_API_BASE}/api/monitor/versions/${encodeURIComponent(
    version.version_id
  )}/screenshot`;
}

export function fetchMonitorHealth(): Promise<MonitorHealthResponse> {
  return requestMonitorJson<MonitorHealthResponse>("/api/monitor/health");
}

export function fetchDashboardSummary(): Promise<DashboardSummary> {
  return requestMonitorJson<DashboardSummary>("/api/dashboard/summary");
}

export function registerSite(payload: SiteRegisterPayload): Promise<RegisteredSite> {
  return requestMonitorJson<RegisteredSite>("/api/sites", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchSites(): Promise<SiteListResponse> {
  return requestMonitorJson<SiteListResponse>("/api/sites");
}

export function fetchSite(siteId: string): Promise<RegisteredSite> {
  return requestMonitorJson<RegisteredSite>(`/api/sites/${encodeURIComponent(siteId)}`);
}

export function updateSiteConfig(
  siteId: string,
  payload: SiteConfigUpdatePayload
): Promise<RegisteredSite> {
  return requestMonitorJson<RegisteredSite>(
    `/api/sites/${encodeURIComponent(siteId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
}

export function startSiteDiscovery(
  siteId: string,
  payload?: SiteDiscoveryPayload
): Promise<SiteDiscoveryStatus> {
  return requestMonitorJson<SiteDiscoveryStatus>(
    `/api/sites/${encodeURIComponent(siteId)}/discover`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload ?? {}),
    }
  );
}

export function fetchSitePages(siteId: string): Promise<DiscoveredPagesResponse> {
  return requestMonitorJson<DiscoveredPagesResponse>(
    `/api/sites/${encodeURIComponent(siteId)}/pages`
  );
}

export function fetchSiteDiscoveryStatus(siteId: string): Promise<SiteDiscoveryStatus> {
  return requestMonitorJson<SiteDiscoveryStatus>(
    `/api/sites/${encodeURIComponent(siteId)}/discovery`
  );
}

export function fetchPagesOverview(params?: {
  site_id?: string;
  discovery_status?: PageDiscoveryStatus;
  page_category?: PageCategory;
  monitoring_status?: PageMonitoringStatus;
  search?: string;
  limit?: number;
  offset?: number;
}): Promise<PagesOverviewResponse> {
  const qs = new URLSearchParams();
  if (params?.site_id) qs.set("site_id", params.site_id);
  if (params?.discovery_status) qs.set("discovery_status", params.discovery_status);
  if (params?.page_category) qs.set("page_category", params.page_category);
  if (params?.monitoring_status) qs.set("monitoring_status", params.monitoring_status);
  if (params?.search) qs.set("search", params.search);
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return requestMonitorJson<PagesOverviewResponse>(`/api/pages${query ? `?${query}` : ""}`);
}

export function fetchLatestPageSnapshot(pageId: string): Promise<PageSnapshotRecord> {
  return requestMonitorJson<PageSnapshotRecord>(
    `/api/pages/${encodeURIComponent(pageId)}/snapshot`
  );
}

export function fetchPageSnapshots(
  pageId: string,
  limit = 50
): Promise<PageSnapshotsHistoryResponse> {
  return requestMonitorJson<PageSnapshotsHistoryResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/snapshots?limit=${limit}`
  );
}

export function fetchPageComponents(
  pageId: string,
  snapshotId?: string
): Promise<PageComponentsResponse> {
  const qs = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : "";
  return requestMonitorJson<PageComponentsResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/components${qs}`
  );
}

export function fetchPageHashes(
  pageId: string,
  snapshotId?: string
): Promise<PageHashesResponse> {
  const qs = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : "";
  return requestMonitorJson<PageHashesResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/hashes${qs}`
  );
}

export function fetchEvents(params?: {
  site_id?: string;
  page_id?: string;
  severity?: EventSeverity;
  status?: EventStatus;
  limit?: number;
  offset?: number;
}): Promise<ChangeEventListResponse> {
  const qs = new URLSearchParams();
  if (params?.site_id) qs.set("site_id", params.site_id);
  if (params?.page_id) qs.set("page_id", params.page_id);
  if (params?.severity) qs.set("severity", params.severity);
  if (params?.status) qs.set("status", params.status);
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return requestMonitorJson<ChangeEventListResponse>(`/api/events${query ? `?${query}` : ""}`);
}

export function fetchEventDetail(eventId: string): Promise<ChangeEventRecord> {
  return requestMonitorJson<ChangeEventRecord>(
    `/api/events/${encodeURIComponent(eventId)}`
  );
}

export function fetchPageEvents(
  pageId: string,
  limit = 50,
  offset = 0
): Promise<ChangeEventListResponse> {
  return requestMonitorJson<ChangeEventListResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/events?limit=${limit}&offset=${offset}`
  );
}

export function updateEventStatus(
  eventId: string,
  status: EventStatus
): Promise<ChangeEventRecord> {
  return requestMonitorJson<ChangeEventRecord>(
    `/api/events/${encodeURIComponent(eventId)}/status`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    }
  );
}

export function fetchEventEvidence(eventId: string): Promise<ChangeEvidenceRecord> {
  return requestMonitorJson<ChangeEvidenceRecord>(
    `/api/events/${encodeURIComponent(eventId)}/evidence`
  );
}

export function resolveEvidenceImageUrl(
  eventId: string,
  kind: "before" | "after" | "diff",
  download = false
): string {
  const suffix = download ? "?download=true" : "";
  return `${MONITOR_API_BASE}/api/events/${encodeURIComponent(eventId)}/evidence/${kind}${suffix}`;
}

export function deleteSite(siteId: string): Promise<import("./types").SiteDeleteResponse> {
  return requestMonitorJson<import("./types").SiteDeleteResponse>(
    `/api/sites/${encodeURIComponent(siteId)}`,
    { method: "DELETE" }
  );
}

export function deleteDiscoveredPage(pageId: string): Promise<import("./types").PageDeleteResponse> {
  return requestMonitorJson<import("./types").PageDeleteResponse>(
    `/api/pages/${encodeURIComponent(pageId)}`,
    { method: "DELETE" }
  );
}

export function clearMonitoringData(
  payload: import("./types").MonitoringClearRequest
): Promise<import("./types").MonitoringClearResponse> {
  return requestMonitorJson<import("./types").MonitoringClearResponse>("/api/monitoring/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function clearDatabase(): Promise<import("./types").DatabaseClearResponse> {
  return requestMonitorJson<import("./types").DatabaseClearResponse>("/api/database/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm: true }),
  });
}

export function capturePageSnapshot(
  pageId: string
): Promise<import("./types").ManualSnapshotCaptureResponse> {
  return requestMonitorJson<import("./types").ManualSnapshotCaptureResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/capture`,
    { method: "POST" }
  );
}

export function resolveSnapshotScreenshotUrl(snapshotId: string, download = false): string {
  const suffix = download ? "?download=true" : "";
  return `${MONITOR_API_BASE}/api/snapshots/${encodeURIComponent(snapshotId)}/screenshot${suffix}`;
}

export function fetchEventComparison(
  eventId: string
): Promise<import("./types").EventComparisonResponse> {
  return requestMonitorJson<import("./types").EventComparisonResponse>(
    `/api/events/${encodeURIComponent(eventId)}/comparison`
  );
}

export function comparePageSnapshots(
  pageId: string,
  fromSnapshotId: string,
  toSnapshotId: string
): Promise<import("./types").SnapshotComparisonResponse> {
  const qs = new URLSearchParams({
    from_snapshot_id: fromSnapshotId,
    to_snapshot_id: toSnapshotId,
  });
  return requestMonitorJson<import("./types").SnapshotComparisonResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/snapshots/compare?${qs.toString()}`
  );
}

export function restorePageBaseline(
  pageId: string,
  snapshotId: string
): Promise<import("./types").BaselineRestoreResponse> {
  return requestMonitorJson<import("./types").BaselineRestoreResponse>(
    `/api/pages/${encodeURIComponent(pageId)}/snapshots/${encodeURIComponent(snapshotId)}/restore`,
    { method: "POST" }
  );
}

export function fetchScans(
  limit = 50,
  siteId?: string
): Promise<import("./types").ScanListResponse> {
  const qs = new URLSearchParams();
  qs.set("limit", String(limit));
  if (siteId) qs.set("site_id", siteId);
  return requestMonitorJson<import("./types").ScanListResponse>(`/api/scans?${qs.toString()}`);
}

export function fetchScanQueue(params?: {
  site_id?: string;
  scan_id?: string;
  status?: QueueJobStatus;
  limit?: number;
}): Promise<ScanQueueSummaryResponse> {
  const qs = new URLSearchParams();
  if (params?.site_id) qs.set("site_id", params.site_id);
  if (params?.scan_id) qs.set("scan_id", params.scan_id);
  if (params?.status) qs.set("status", params.status);
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  const query = qs.toString();
  return requestMonitorJson<ScanQueueSummaryResponse>(`/api/queue${query ? `?${query}` : ""}`);
}

export function startScan(
  payload: import("./types").ScanStartPayload
): Promise<import("./types").ScanRunRecord> {
  return requestMonitorJson<import("./types").ScanRunRecord>("/api/scans", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchScanDetail(
  scanId: string
): Promise<import("./types").ScanDetailResponse> {
  return requestMonitorJson<import("./types").ScanDetailResponse>(
    `/api/scans/${encodeURIComponent(scanId)}`
  );
}

export function deleteScanHistoryEntry(
  scanId: string
): Promise<{ status: string; scan_id: string }> {
  return requestMonitorJson<{ status: string; scan_id: string }>(
    `/api/scans/${encodeURIComponent(scanId)}`,
    { method: "DELETE" }
  );
}

export function resolveMonitorAssetUrl(path: string | null | undefined): string | null {
  if (!path) return null;
  if (path.startsWith("http://") || path.startsWith("https://")) return path;
  return `${MONITOR_API_BASE}${path.startsWith("/") ? "" : "/"}${path}`;
}
