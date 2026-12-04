import { useCallback, useEffect, useState } from "react";
import { Camera, RefreshCw, Trash2 } from "lucide-react";
import {
  clearDatabase,
  deleteScanHistoryEntry,
  fetchHealth,
  fetchMonitorHealth,
  fetchScanDetail,
  fetchScans,
  fetchSites,
  startScan,
} from "./api";
import {
  ClearDatabaseModal,
  NewScanPanel,
  ScanDetailsPanel,
  ScanHistoryPanel,
  ScreenshotLightboxModal,
} from "./components/ScanWorkspace";
import type {
  RegisteredSite,
  ScanPageResultRecord,
  ScanRunRecord,
  ScanStartPayload,
} from "./types";

export default function App() {
  const [scans, setScans] = useState<ScanRunRecord[]>([]);
  const [sites, setSites] = useState<RegisteredSite[]>([]);
  const [selectedScanId, setSelectedScanId] = useState<string | null>(null);
  const [selectedScan, setSelectedScan] = useState<ScanRunRecord | null>(null);
  const [scanPages, setScanPages] = useState<ScanPageResultRecord[]>([]);

  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [submittingScan, setSubmittingScan] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [backendConnected, setBackendConnected] = useState<boolean>(true);
  const [lightboxState, setLightboxState] = useState<{
    page: ScanPageResultRecord;
    mode: "side-by-side" | "overlay";
  } | null>(null);
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [clearingDatabase, setClearingDatabase] = useState(false);
  const [clearError, setClearError] = useState<string | null>(null);
  const [resetCounter, setResetCounter] = useState(0);

  const loadScansAndSites = useCallback(async () => {
    try {
      const [h, mh, scansRes, sitesRes] = await Promise.all([
        fetchHealth().catch(() => null),
        fetchMonitorHealth().catch(() => null),
        fetchScans(50),
        fetchSites().catch(() => ({ total: 0, sites: [] as RegisteredSite[] })),
      ]);
      setBackendConnected(Boolean(h?.database_connected && mh?.database_connected));
      setScans(scansRes.scans);
      setSites(sitesRes.sites);
      setSelectedScanId((prev) => {
        if (prev && scansRes.scans.some((s) => s.scan_id === prev)) return prev;
        return scansRes.scans[0]?.scan_id ?? null;
      });
    } catch {
      setBackendConnected(false);
    } finally {
      setLoadingList(false);
    }
  }, []);

  const loadSelectedDetail = useCallback(async (scanId: string | null) => {
    if (!scanId) {
      setSelectedScan(null);
      setScanPages([]);
      return;
    }
    setLoadingDetail(true);
    try {
      const res = await fetchScanDetail(scanId);
      setSelectedScan(res.scan);
      setScanPages(res.pages);
      setScans((prev) => prev.map((s) => (s.scan_id === res.scan.scan_id ? res.scan : s)));
    } catch {
      setSelectedScan(null);
      setScanPages([]);
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void loadScansAndSites();
  }, [loadScansAndSites]);

  useEffect(() => {
    void loadSelectedDetail(selectedScanId);
  }, [selectedScanId, loadSelectedDetail]);

  // Poll live while any scan in history (or the selected scan) is running
  useEffect(() => {
    const anyRunning = scans.some((s) => s.status === "running") || selectedScan?.status === "running";
    if (!anyRunning) return;

    const timer = window.setInterval(() => {
      void loadScansAndSites();
      if (selectedScanId) {
        void loadSelectedDetail(selectedScanId);
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [scans, selectedScan?.status, selectedScanId, loadScansAndSites, loadSelectedDetail]);

  const handleStartScan = async (payload: ScanStartPayload) => {
    setSubmittingScan(true);
    setScanError(null);
    try {
      const created = await startScan(payload);
      setScans((prev) => [created, ...prev]);
      setSelectedScanId(created.scan_id);
      setSelectedScan(created);
      setScanPages([]);
    } catch (err) {
      setScanError(err instanceof Error ? err.message : "Failed to start scan.");
    } finally {
      setSubmittingScan(false);
    }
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
                : "bg-rose-50 text-rose-700 ring-rose-200"
                }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${backendConnected ? "bg-emerald-500" : "bg-rose-500"
                  }`}
              />
              {backendConnected ? "Connected" : "Offline"}
            </span>
            <button
              type="button"
              onClick={() => {
                void loadScansAndSites();
                if (selectedScanId) void loadSelectedDetail(selectedScanId);
              }}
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
        <div className="grid gap-6 lg:grid-cols-12 lg:items-start">
          {/* Left Panel: New Scan & Scan History */}
          <aside className="space-y-5 lg:col-span-4 lg:sticky lg:top-20">
            <NewScanPanel
              sites={sites}
              submitting={submittingScan}
              error={scanError}
              resetKey={resetCounter}
              onStartScan={handleStartScan}
            />
            <ScanHistoryPanel
              scans={scans}
              selectedScanId={selectedScanId}
              loading={loadingList}
              onSelectScan={(id) => setSelectedScanId(id)}
              onRemoveScan={handleRemoveScan}
            />
          </aside>

          {/* Right Panel: Selected Scan Details, Filters, Scan Summary & Highlighted Screenshots */}
          <section className="min-w-0 lg:col-span-8">
            <ScanDetailsPanel
              scan={selectedScan}
              pages={scanPages}
              loading={loadingDetail}
              hasSites={sites.length > 0}
              onOpenLightbox={(page, mode = "side-by-side") =>
                setLightboxState({ page, mode })
              }
              onRefreshScan={() => loadSelectedDetail(selectedScanId)}
            />
          </section>
        </div>
      </main>

      <ScreenshotLightboxModal
        page={lightboxState?.page ?? null}
        initialMode={lightboxState?.mode ?? "side-by-side"}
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
