import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Camera, RefreshCw, Trash2 } from "lucide-react";
import {
  clearDatabase,
  deleteScanHistoryEntry,
  fetchHealth,
  fetchMonitorHealth,
  fetchPagesOverview,
  fetchScanDetail,
  fetchScanQueue,
  fetchScans,
  fetchSites,
  isAbortError,
  startScan,
} from "./api";
import {
  ClearDatabaseModal,
  DiscoveredPagesPanel,
  type EvidenceImageKey,
  type LightboxMode,
  NewScanPanel,
  QueueStatusPanel,
  RegisteredSitesPanel,
  ScanDetailsPanel,
  ScanHistoryPanel,
  ScreenshotLightboxModal,
} from "./components/ScanWorkspace";
import type {
  PageCategory,
  PageMonitoringStatus,
  PageOverviewRecord,
  RegisteredSite,
  ScanPageResultRecord,
  ScanQueueSummaryResponse,
  ScanRunRecord,
  ScanStartPayload,
} from "./types";

const INVENTORY_PAGE_LIMIT = 15;
const ACTIVE_SCAN_POLL_MS = 3000;
const BACKGROUND_QUEUE_POLL_MS = 5000;
const RECOVERY_BASE_POLL_MS = 5000;
const MAX_BACKOFF_MS = 60000;
const SEARCH_DEBOUNCE_MS = 250;

function formatBackendError(err: unknown): string {
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return "Backend service is temporarily unavailable (502 / network error).";
}

export default function App() {
  const [scans, setScans] = useState<ScanRunRecord[]>([]);
  const [sites, setSites] = useState<RegisteredSite[]>([]);
  const [selectedSiteId, setSelectedSiteId] = useState<string | null>(null);
  const [queueSummary, setQueueSummary] = useState<ScanQueueSummaryResponse | null>(null);
  const [selectedScanId, setSelectedScanId] = useState<string | null>(null);
  const [selectedScan, setSelectedScan] = useState<ScanRunRecord | null>(null);
  const [scanPages, setScanPages] = useState<ScanPageResultRecord[]>([]);

  const [inventoryPages, setInventoryPages] = useState<PageOverviewRecord[]>([]);
  const [inventoryTotal, setInventoryTotal] = useState(0);
  const [inventoryLoading, setInventoryLoading] = useState(false);
  const [pageCategoryFilter, setPageCategoryFilter] = useState<PageCategory | "">("");
  const [pageStatusFilter, setPageStatusFilter] = useState<PageMonitoringStatus | "">("");
  const [pageSearch, setPageSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [pageOffset, setPageOffset] = useState(0);

  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [submittingScan, setSubmittingScan] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [backendConnected, setBackendConnected] = useState<boolean>(true);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [pollEpoch, setPollEpoch] = useState(0);
  const [lightboxState, setLightboxState] = useState<{
    page: ScanPageResultRecord;
    mode: LightboxMode;
    image?: EvidenceImageKey;
    regionIndex?: number | null;
  } | null>(null);
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [clearingDatabase, setClearingDatabase] = useState(false);
  const [clearError, setClearError] = useState<string | null>(null);
  const [resetCounter, setResetCounter] = useState(0);

  const mountedRef = useRef(true);
  const actionControllerRef = useRef<AbortController | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      actionControllerRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(pageSearch);
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [pageSearch]);

  const selectedSite = useMemo(
    () => sites.find((s) => s.site_id === selectedSiteId) ?? null,
    [sites, selectedSiteId]
  );

  const checkBackendHealth = useCallback(async (signal?: AbortSignal): Promise<boolean> => {
    try {
      let healthFailure: unknown = null;
      const [h, mh] = await Promise.all([
        fetchHealth({ signal }).catch((err) => {
          if (isAbortError(err)) throw err;
          healthFailure = err;
          return null;
        }),
        fetchMonitorHealth({ signal }).catch((err) => {
          if (isAbortError(err)) throw err;
          if (!healthFailure) healthFailure = err;
          return null;
        }),
      ]);
      if (!mountedRef.current || signal?.aborted) return false;
      const ok = Boolean(h?.database_connected && mh?.database_connected);
      setBackendConnected(ok);
      if (ok) {
        setBackendError(null);
      } else if (healthFailure) {
        setBackendError(formatBackendError(healthFailure));
      } else {
        setBackendError("Backend database readiness check reported degraded status.");
      }
      return ok;
    } catch (err) {
      if (isAbortError(err)) return false;
      if (mountedRef.current) {
        setBackendConnected(false);
        setBackendError(formatBackendError(err));
      }
      return false;
    }
  }, []);

  const loadScansAndSites = useCallback(
    async (signal?: AbortSignal): Promise<boolean> => {
      try {
        const [scansRes, sitesRes, queueRes] = await Promise.all([
          fetchScans(50, selectedSiteId ?? undefined, { signal }),
          fetchSites({ signal }),
          fetchScanQueue({ site_id: selectedSiteId ?? undefined, limit: 0 }, { signal }).catch(
            (err) => {
              if (isAbortError(err)) throw err;
              return null;
            }
          ),
        ]);
        if (!mountedRef.current || signal?.aborted) return true;
        setBackendConnected(true);
        setBackendError(null);
        setScans(scansRes.scans);
        setSites(sitesRes.sites);
        if (queueRes !== null) {
          setQueueSummary(queueRes);
        }
        if (selectedSiteId && !sitesRes.sites.some((s) => s.site_id === selectedSiteId)) {
          setSelectedSiteId(null);
        }
        setSelectedScanId((prev) => {
          if (prev && scansRes.scans.some((s) => s.scan_id === prev)) return prev;
          return scansRes.scans[0]?.scan_id ?? null;
        });
        return true;
      } catch (err) {
        if (isAbortError(err)) return true;
        if (mountedRef.current) {
          setBackendConnected(false);
          setBackendError(formatBackendError(err));
        }
        return false;
      } finally {
        if (mountedRef.current && !signal?.aborted) {
          setLoadingList(false);
        }
      }
    },
    [selectedSiteId]
  );

  const loadInventory = useCallback(
    async (signal?: AbortSignal, options?: { silent?: boolean }): Promise<boolean> => {
      if (!options?.silent) {
        setInventoryLoading(true);
      }
      try {
        const res = await fetchPagesOverview(
          {
            site_id: selectedSiteId ?? undefined,
            page_category: pageCategoryFilter || undefined,
            monitoring_status: pageStatusFilter || undefined,
            search: debouncedSearch.trim() || undefined,
            limit: INVENTORY_PAGE_LIMIT,
            offset: pageOffset,
          },
          { signal }
        );
        if (!mountedRef.current || signal?.aborted) return true;
        setInventoryPages(res.pages);
        setInventoryTotal(res.total);
        return true;
      } catch (err) {
        if (isAbortError(err)) return true;
        if (mountedRef.current) {
          setInventoryPages([]);
          setInventoryTotal(0);
        }
        return false;
      } finally {
        if (mountedRef.current && !signal?.aborted && !options?.silent) {
          setInventoryLoading(false);
        }
      }
    },
    [selectedSiteId, pageCategoryFilter, pageStatusFilter, debouncedSearch, pageOffset]
  );

  const loadSelectedDetail = useCallback(
    async (scanId: string | null, signal?: AbortSignal): Promise<boolean> => {
      if (!scanId) {
        if (mountedRef.current) {
          setSelectedScan(null);
          setScanPages([]);
        }
        return true;
      }
      setLoadingDetail(true);
      try {
        const res = await fetchScanDetail(scanId, { signal });
        if (!mountedRef.current || signal?.aborted) return true;
        setSelectedScan(res.scan);
        setScanPages(res.pages);
        setScans((prev) => {
          const idx = prev.findIndex((s) => s.scan_id === res.scan.scan_id);
          if (idx === -1) return prev;
          const existing = prev[idx];
          if (
            existing.status === res.scan.status &&
            existing.pages_scanned === res.scan.pages_scanned &&
            existing.changed_count === res.scan.changed_count &&
            existing.failed_count === res.scan.failed_count
          ) {
            return prev;
          }
          const next = [...prev];
          next[idx] = res.scan;
          return next;
        });
        return true;
      } catch (err) {
        if (isAbortError(err)) return true;
        if (mountedRef.current) {
          setSelectedScan(null);
          setScanPages([]);
        }
        return false;
      } finally {
        if (mountedRef.current && !signal?.aborted) {
          setLoadingDetail(false);
        }
      }
    },
    []
  );

  // Initial health check on mount
  useEffect(() => {
    const controller = new AbortController();
    void checkBackendHealth(controller.signal);
    return () => controller.abort();
  }, [checkBackendHealth]);

  useEffect(() => {
    const controller = new AbortController();
    void loadScansAndSites(controller.signal);
    return () => controller.abort();
  }, [loadScansAndSites]);

  useEffect(() => {
    const controller = new AbortController();
    void loadInventory(controller.signal);
    return () => controller.abort();
  }, [loadInventory]);

  useEffect(() => {
    const controller = new AbortController();
    void loadSelectedDetail(selectedScanId, controller.signal);
    return () => controller.abort();
  }, [selectedScanId, loadSelectedDetail]);

  const anyScanRunning =
    scans.some((s) => s.status === "running") || selectedScan?.status === "running";
  const anyQueueRunning = (queueSummary?.running ?? 0) > 0;
  const isPollingActive = anyScanRunning || anyQueueRunning;

  const selectedScanIdRef = useRef<string | null>(selectedScanId);
  selectedScanIdRef.current = selectedScanId;
  const selectedScanRef = useRef<ScanRunRecord | null>(selectedScan);
  selectedScanRef.current = selectedScan;
  const loadScansAndSitesRef = useRef(loadScansAndSites);
  loadScansAndSitesRef.current = loadScansAndSites;
  const loadInventoryRef = useRef(loadInventory);
  loadInventoryRef.current = loadInventory;
  const loadSelectedDetailRef = useRef(loadSelectedDetail);
  loadSelectedDetailRef.current = loadSelectedDetail;
  const anyScanRunningRef = useRef(anyScanRunning);
  anyScanRunningRef.current = anyScanRunning;

  const checkBackendHealthRef = useRef(checkBackendHealth);
  checkBackendHealthRef.current = checkBackendHealth;
  const backendConnectedRef = useRef(backendConnected);
  backendConnectedRef.current = backendConnected;

  // Sequential, visibility-aware polling with exponential backoff and automatic recovery
  useEffect(() => {
    const shouldPoll = isPollingActive || !backendConnected;
    if (!shouldPoll) {
      return;
    }

    let cancelled = false;
    let timerId: number | null = null;
    let activeController: AbortController | null = null;
    let inFlight = false;
    let failures = backendConnected ? 0 : 1;

    const clearTimer = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
    };

    const scheduleNext = (delayMs: number) => {
      if (cancelled || document.hidden) return;
      clearTimer();
      timerId = window.setTimeout(() => {
        void runTick();
      }, delayMs);
    };

    const nextBackoffMs = (failureCount: number) => {
      const baseMs = backendConnectedRef.current
        ? anyScanRunningRef.current
          ? ACTIVE_SCAN_POLL_MS
          : BACKGROUND_QUEUE_POLL_MS
        : RECOVERY_BASE_POLL_MS;
      return Math.min(MAX_BACKOFF_MS, baseMs * 2 ** Math.max(0, failureCount - 1));
    };

    const runTick = async () => {
      if (cancelled || document.hidden || inFlight) return;

      inFlight = true;
      activeController = new AbortController();
      const { signal } = activeController;

      try {
        // When offline, probe health only (avoid spamming 5 endpoints during a 502 recovery)
        if (!backendConnectedRef.current) {
          const recovered = await checkBackendHealthRef.current(signal);
          if (cancelled || signal.aborted) return;
          if (!recovered) {
            failures += 1;
            scheduleNext(nextBackoffMs(failures));
            return;
          }
          failures = 0;
        }

        const currentScanId = selectedScanIdRef.current;
        const currentDetail = selectedScanRef.current;
        const shouldPollDetail =
          Boolean(currentScanId) &&
          (currentDetail === null ||
            currentDetail.scan_id !== currentScanId ||
            currentDetail.status === "running");

        const listOk = await loadScansAndSitesRef.current(signal);
        if (cancelled || signal.aborted) return;
        if (!listOk) {
          failures += 1;
          scheduleNext(nextBackoffMs(failures));
          return;
        }

        const [invOk, detailOk] = await Promise.all([
          loadInventoryRef.current(signal, { silent: true }),
          shouldPollDetail && currentScanId
            ? loadSelectedDetailRef.current(currentScanId, signal)
            : Promise.resolve(true),
        ]);
        if (cancelled || signal.aborted) return;

        if (invOk && detailOk) {
          failures = 0;
          const baseMs = anyScanRunningRef.current
            ? ACTIVE_SCAN_POLL_MS
            : BACKGROUND_QUEUE_POLL_MS;
          scheduleNext(baseMs);
        } else {
          failures += 1;
          scheduleNext(nextBackoffMs(failures));
        }
      } finally {
        inFlight = false;
      }
    };

    const handleVisibilityChange = () => {
      if (cancelled) return;
      if (document.hidden) {
        clearTimer();
        activeController?.abort();
      } else if (!inFlight) {
        void runTick();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    const initialDelay = !backendConnected
      ? RECOVERY_BASE_POLL_MS
      : anyScanRunning
        ? ACTIVE_SCAN_POLL_MS
        : BACKGROUND_QUEUE_POLL_MS;
    if (!document.hidden) {
      scheduleNext(initialDelay);
    }

    return () => {
      cancelled = true;
      clearTimer();
      activeController?.abort();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [isPollingActive, backendConnected, pollEpoch]);

  const handleManualRefresh = useCallback(() => {
    actionControllerRef.current?.abort();
    const controller = new AbortController();
    actionControllerRef.current = controller;
    const { signal } = controller;
    setPollEpoch((e) => e + 1);
    void checkBackendHealth(signal);
    void loadScansAndSites(signal);
    void loadInventory(signal);
    if (selectedScanId) {
      void loadSelectedDetail(selectedScanId, signal);
    }
  }, [checkBackendHealth, loadScansAndSites, loadInventory, loadSelectedDetail, selectedScanId]);

  const handleStartScan = async (payload: ScanStartPayload) => {
    setSubmittingScan(true);
    setScanError(null);
    setPollEpoch((e) => e + 1);
    try {
      const created = await startScan(payload);
      if (!mountedRef.current) return;
      actionControllerRef.current?.abort();
      const controller = new AbortController();
      actionControllerRef.current = controller;
      setScans((prev) => [created, ...prev]);
      setSelectedScanId(created.scan_id);
      setSelectedScan(created);
      setScanPages([]);
      void loadScansAndSites(controller.signal);
      void loadInventory(controller.signal, { silent: true });
    } catch (err) {
      if (mountedRef.current) {
        setScanError(err instanceof Error ? err.message : "Failed to start scan.");
      }
    } finally {
      if (mountedRef.current) {
        setSubmittingScan(false);
      }
    }
  };

  const handleQuickScanSite = async (site: RegisteredSite) => {
    await handleStartScan({
      url: site.base_url,
      max_pages: site.max_pages || 10,
      include_summary: true,
      include_screenshots: true,
      crawl_depth: site.crawl_depth ?? 6,
      sitemap_url: site.sitemap_url ?? null,
      monitoring_scope: site.monitoring_scope ?? "same_domain",
      discover_api_endpoints: Boolean(site.discover_api_endpoints),
    });
  };

  const handleRemoveScan = async (scanId: string) => {
    await deleteScanHistoryEntry(scanId);
    const remaining = scans.filter((s) => s.scan_id !== scanId);
    setScans(remaining);
    if (selectedScanId === scanId) {
      setSelectedScanId(remaining[0]?.scan_id ?? null);
    }
  };

  const handleConfirmClearDatabase = async () => {
    setClearingDatabase(true);
    setClearError(null);
    try {
      await clearDatabase();
      setScans([]);
      setSites([]);
      setSelectedSiteId(null);
      setQueueSummary(null);
      setInventoryPages([]);
      setInventoryTotal(0);
      setPageCategoryFilter("");
      setPageStatusFilter("");
      setPageSearch("");
      setPageOffset(0);
      setSelectedScanId(null);
      setSelectedScan(null);
      setScanPages([]);
      setScanError(null);
      setLightboxState(null);
      setResetCounter((c) => c + 1);
      setClearModalOpen(false);
      await loadScansAndSites();
    } catch (err) {
      setClearError(err instanceof Error ? err.message : "Failed to clear database.");
    } finally {
      setClearingDatabase(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Compact Header */}
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-teal-600 text-white shadow-sm">
              <Camera className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-slate-900">
                Website Change Monitor
              </h1>
              <p className="text-xs text-slate-500">
                Scan pages, compare baselines, and inspect visual &amp; content differences
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5 text-xs">
            <span
              className={`hidden sm:inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-medium ring-1 ${backendConnected
                ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                : loadingList
                  ? "bg-amber-50 text-amber-700 ring-amber-200"
                  : "bg-rose-50 text-rose-700 ring-rose-200"
                }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${backendConnected
                  ? "bg-emerald-500"
                  : loadingList
                    ? "animate-pulse bg-amber-500"
                    : "bg-rose-500"
                  }`}
              />
              {backendConnected ? "Connected" : loadingList ? "Waking backend..." : "Offline"}
            </span>
            <button
              type="button"
              onClick={handleManualRefresh}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
            <button
              type="button"
              onClick={() => {
                setClearError(null);
                setClearModalOpen(true);
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-700"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Clear Database
            </button>
          </div>
        </div>
      </header>

      {/* Responsive Two-Column Workspace */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {!backendConnected && backendError && (
          <div
            role="alert"
            className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800"
          >
            <div>
              <span className="font-semibold">Backend temporarily unavailable:</span>{" "}
              <span>{backendError}</span>{" "}
              <span className="text-xs text-rose-700">
                (Retrying automatically with exponential backoff.)
              </span>
            </div>
            <button
              type="button"
              onClick={handleManualRefresh}
              className="rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-medium text-rose-800 hover:bg-rose-100"
            >
              Retry Now
            </button>
          </div>
        )}
        <div className="grid gap-6 lg:grid-cols-12 lg:items-start">
          {/* Left Panel: New Scan, Registered Websites, Queue Status & Scan History */}
          <aside className="space-y-4 lg:col-span-4 lg:sticky lg:top-20">
            <NewScanPanel
              sites={sites}
              selectedSite={selectedSite}
              submitting={submittingScan}
              error={scanError}
              resetKey={resetCounter}
              onStartScan={handleStartScan}
            />
            <RegisteredSitesPanel
              sites={sites}
              selectedSiteId={selectedSiteId}
              onSelectSite={(siteId) => {
                setSelectedSiteId(siteId);
                setPageOffset(0);
              }}
              onQuickScanSite={handleQuickScanSite}
              submittingScan={submittingScan}
            />
            <QueueStatusPanel queue={queueSummary} />
            <ScanHistoryPanel
              scans={scans}
              selectedScanId={selectedScanId}
              loading={loadingList}
              onSelectScan={(id) => setSelectedScanId(id)}
              onRemoveScan={handleRemoveScan}
            />
          </aside>

          {/* Right Panel: Selected Scan Details, Discovered Pages Inventory & Screenshots */}
          <section className="min-w-0 space-y-5 lg:col-span-8">
            <ScanDetailsPanel
              scan={selectedScan}
              pages={scanPages}
              loading={loadingDetail}
              hasSites={sites.length > 0}
              onOpenLightbox={(page, mode = "side-by-side", image = "before", regionIndex = null) =>
                setLightboxState({ page, mode, image, regionIndex })
              }
            />
            {sites.length > 0 && (
              <DiscoveredPagesPanel
                pages={inventoryPages}
                total={inventoryTotal}
                loading={inventoryLoading}
                categoryFilter={pageCategoryFilter}
                statusFilter={pageStatusFilter}
                search={pageSearch}
                offset={pageOffset}
                limit={INVENTORY_PAGE_LIMIT}
                onChangeCategory={(v) => {
                  setPageCategoryFilter(v);
                  setPageOffset(0);
                }}
                onChangeStatus={(v) => {
                  setPageStatusFilter(v);
                  setPageOffset(0);
                }}
                onChangeSearch={(v) => {
                  setPageSearch(v);
                  setPageOffset(0);
                }}
                onChangeOffset={(next) => setPageOffset(next)}
              />
            )}
          </section>
        </div>
      </main>

      <ScreenshotLightboxModal
        page={lightboxState?.page ?? null}
        initialMode={lightboxState?.mode ?? "side-by-side"}
        initialImage={lightboxState?.image ?? "before"}
        initialRegionIndex={lightboxState?.regionIndex ?? null}
        onClose={() => setLightboxState(null)}
      />

      <ClearDatabaseModal
        open={clearModalOpen}
        clearing={clearingDatabase}
        error={clearError}
        onCancel={() => {
          if (!clearingDatabase) {
            setClearError(null);
            setClearModalOpen(false);
          }
        }}
        onConfirm={handleConfirmClearDatabase}
      />
    </div>
  );
}
