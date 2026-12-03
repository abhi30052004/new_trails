import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Camera,
  FileSearch,
  Globe,
  Image as ImageIcon,
  Layers,
  LayoutDashboard,
  Settings as SettingsIcon,
} from "lucide-react";
import {
  fetchDashboardSummary,
  fetchHealth,
  fetchMonitorHealth,
  fetchSites,
} from "./api";
import {
  CaptureSnapshotModal,
  ClearDatabaseModal,
  RegisterWebsiteModal,
} from "./components/DashboardModals";
import {
  ChangeEventsView,
  DashboardOverview,
  DiscoveredPagesView,
  EvidenceViewer,
  SnapshotExplorer,
  SystemStatusSettings,
  WebsitesManager,
} from "./components/MonitoringDashboardViews";
import WebsiteMonitoring from "./components/WebsiteMonitoring";
import type {
  DashboardSummary,
  EventSeverity,
  HealthResponse,
  MonitorHealthResponse,
  RegisteredSite,
} from "./types";

type NavSection =
  | "dashboard"
  | "websites"
  | "pages"
  | "monitoring"
  | "events"
  | "evidence"
  | "snapshots"
  | "settings";

const NAV_ITEMS: { id: NavSection; label: string; icon: typeof LayoutDashboard }[] = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "websites", label: "Websites", icon: Globe },
  { id: "pages", label: "Discovered Pages", icon: Layers },
  { id: "monitoring", label: "Monitoring", icon: Activity },
  { id: "events", label: "Change Events", icon: AlertTriangle },
  { id: "evidence", label: "Evidence Viewer", icon: ImageIcon },
  { id: "snapshots", label: "Snapshot Explorer", icon: FileSearch },
  { id: "settings", label: "Settings", icon: SettingsIcon },
];

export default function App() {
  const [activeNav, setActiveNav] = useState<NavSection>("dashboard");

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [monitorHealth, setMonitorHealth] = useState<MonitorHealthResponse | null>(null);
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [sites, setSites] = useState<RegisteredSite[]>([]);
  const [loadingGlobal, setLoadingGlobal] = useState(true);
  const [backendError, setBackendError] = useState<string | null>(null);

  // Cross-view selection state
  const [pagesSiteFilter, setPagesSiteFilter] = useState<string | null>(null);
  const [monitoringTargetId, setMonitoringTargetId] = useState<string | null>(null);
  const [eventsPageFilter, setEventsPageFilter] = useState<string | null>(null);
  const [eventsSeverityFilter, setEventsSeverityFilter] = useState<EventSeverity | "">("");
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [selectedSnapshotPageId, setSelectedSnapshotPageId] = useState<string | null>(null);
  const [registerModalOpen, setRegisterModalOpen] = useState(false);
  const [captureModalOpen, setCaptureModalOpen] = useState(false);
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [dataVersion, setDataVersion] = useState(0);

  const loadGlobalData = useCallback(async () => {
    setLoadingGlobal(true);
    setBackendError(null);
    try {
      const [h, mh, sum, sitesRes] = await Promise.all([
        fetchHealth().catch(() => null),
        fetchMonitorHealth().catch(() => null),
        fetchDashboardSummary(),
        fetchSites(),
      ]);
      setHealth(h);
      setMonitorHealth(mh);
      setSummary(sum);
      setSites(sitesRes.sites);
      if (!h?.database_connected || !mh?.database_connected) {
        setBackendError("Backend or SQLite database reported degraded connectivity.");
      }
    } catch (err) {
      setHealth(null);
      setMonitorHealth(null);
      setBackendError(
        err instanceof Error ? err.message : "Backend API is unreachable."
      );
    } finally {
      setLoadingGlobal(false);
    }
  }, []);

  useEffect(() => {
    void loadGlobalData();
  }, [loadGlobalData]);

  // const backendHealthy = Boolean(
  //   !backendError && health?.database_connected && monitorHealth?.database_connected
  // );

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Top Bar */}
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-teal-600 text-white shadow-sm">
              <Camera className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-slate-900">
                SiteWatch Monitoring Platform
              </h1>
              <p className="text-xs text-slate-500">
                Website Discovery, DOM Snapshots, Change Events &amp; Visual Evidence
              </p>
            </div>
          </div>

          {/*
          <div className="flex items-center gap-3 text-xs">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 font-medium ring-1 ${
                backendHealthy
                  ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
                  : "bg-rose-50 text-rose-700 ring-rose-200"
              }`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  backendHealthy ? "bg-emerald-500" : "bg-rose-500"
                }`}
              />
              {backendHealthy ? "Backend Connected" : "Backend Unreachable"}
            </span>

            {monitorHealth && (
              <span
                className={`hidden sm:inline-flex items-center gap-1.5 rounded-full px-3 py-1 font-medium ring-1 ${
                  monitorHealth.scheduler.running
                    ? "bg-sky-50 text-sky-700 ring-sky-200"
                    : "bg-slate-100 text-slate-600 ring-slate-200"
                }`}
              >
                Scheduler: {monitorHealth.scheduler.running ? "Running" : "Stopped"}
              </span>
            )}
          </div>
          */}
        </div>
      </header>

      <div className="mx-auto flex max-w-7xl flex-col gap-6 px-4 py-6 sm:px-6 lg:flex-row">
        {/* Sidebar Navigation */}
        <aside className="lg:w-56 shrink-0">
          <nav
            aria-label="Primary navigation"
            className="flex gap-1 overflow-x-auto rounded-xl border border-slate-200 bg-white p-1.5 shadow-sm lg:flex-col"
          >
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = activeNav === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveNav(item.id)}
                  className={`flex shrink-0 items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium transition ${
                    active
                      ? "bg-teal-600 text-white shadow-sm"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  }`}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>
        </aside>

        {/* Main Workspace */}
        <main className="min-w-0 flex-1">
          {activeNav === "dashboard" && (
            <DashboardOverview
              summary={summary}
              loading={loadingGlobal}
              error={backendError}
              onRefresh={() => void loadGlobalData()}
              onNavigate={(tab) => setActiveNav(tab)}
              onOpenEventEvidence={(eventId) => {
                setSelectedEventId(eventId);
                setActiveNav("evidence");
              }}
              onFilterSeverity={(severity) => {
                setEventsSeverityFilter(severity);
                setEventsPageFilter(null);
                setActiveNav("events");
              }}
              onOpenRegisterModal={() => setRegisterModalOpen(true)}
              onOpenCaptureModal={() => setCaptureModalOpen(true)}
              onOpenClearModal={() => setClearModalOpen(true)}
            />
          )}

          {activeNav === "websites" && (
            <WebsitesManager
              key={`websites-${dataVersion}`}
              sites={sites}
              onSitesChanged={async () => {
                await loadGlobalData();
                setDataVersion((v) => v + 1);
              }}
              onOpenSnapshot={(pageId) => {
                setSelectedSnapshotPageId(pageId);
                setActiveNav("snapshots");
              }}
              onViewAllPages={(siteId) => {
                setPagesSiteFilter(siteId);
                setActiveNav("pages");
              }}
              onOpenRegisterModal={() => setRegisterModalOpen(true)}
            />
          )}

          {activeNav === "pages" && (
            <DiscoveredPagesView
              key={`pages-${dataVersion}`}
              sites={sites}
              initialSiteId={pagesSiteFilter}
              onOpenSnapshots={(pageId) => {
                setSelectedSnapshotPageId(pageId);
                setActiveNav("snapshots");
              }}
              onOpenEvents={(pageId) => {
                setEventsPageFilter(pageId);
                setEventsSeverityFilter("");
                setActiveNav("events");
              }}
              onOpenMonitoring={(targetId) => {
                setMonitoringTargetId(targetId);
                setActiveNav("monitoring");
              }}
              onPagesChanged={loadGlobalData}
            />
          )}

          {activeNav === "monitoring" && (
            <WebsiteMonitoring
              key={`monitoring-${dataVersion}`}
              initialTargetId={monitoringTargetId}
              onOpenSnapshots={(pageId) => {
                setSelectedSnapshotPageId(pageId);
                setActiveNav("snapshots");
              }}
              onOpenEvents={(pageId) => {
                setEventsPageFilter(pageId);
                setEventsSeverityFilter("");
                setActiveNav("events");
              }}
            />
          )}

          {activeNav === "events" && (
            <ChangeEventsView
              key={`events-${dataVersion}`}
              sites={sites}
              initialPageId={eventsPageFilter}
              initialSeverity={eventsSeverityFilter}
              onViewEvidence={(eventId) => {
                setSelectedEventId(eventId);
                setActiveNav("evidence");
              }}
              onInspectSnapshot={(pageId) => {
                setSelectedSnapshotPageId(pageId);
                setActiveNav("snapshots");
              }}
            />
          )}

          {activeNav === "evidence" && (
            <EvidenceViewer
              key={`evidence-${dataVersion}`}
              selectedEventId={selectedEventId}
              onSelectEventId={(eventId) => setSelectedEventId(eventId || null)}
            />
          )}

          {activeNav === "snapshots" && (
            <SnapshotExplorer
              key={`snapshots-${dataVersion}`}
              selectedPageId={selectedSnapshotPageId}
              onSelectPageId={(pageId) => setSelectedSnapshotPageId(pageId || null)}
              onOpenEventEvidence={(eventId) => {
                setSelectedEventId(eventId);
                setActiveNav("evidence");
              }}
              onPagesChanged={loadGlobalData}
            />
          )}

          {activeNav === "settings" && (
            <SystemStatusSettings
              health={health}
              monitorHealth={monitorHealth}
              summary={summary}
              onRefreshSystem={loadGlobalData}
              onOpenClearModal={() => setClearModalOpen(true)}
            />
          )}
        </main>
      </div>

      <RegisterWebsiteModal
        open={registerModalOpen}
        onClose={() => setRegisterModalOpen(false)}
        onCompleted={async () => {
          await loadGlobalData();
          setDataVersion((v) => v + 1);
        }}
      />

      <CaptureSnapshotModal
        open={captureModalOpen}
        sites={sites}
        initialSiteId={pagesSiteFilter}
        initialPageId={selectedSnapshotPageId}
        onClose={() => setCaptureModalOpen(false)}
        onCaptured={async () => {
          await loadGlobalData();
          setDataVersion((v) => v + 1);
        }}
        onInspectPage={(pageId) => {
          setSelectedSnapshotPageId(pageId);
          setActiveNav("snapshots");
        }}
        onCompareEvent={(eventId) => {
          setSelectedEventId(eventId);
          setActiveNav("evidence");
        }}
      />

      <ClearDatabaseModal
        open={clearModalOpen}
        sites={sites}
        onClose={() => setClearModalOpen(false)}
        onCleared={async (res) => {
          if (res.scope === "all") {
            setSelectedEventId(null);
            setSelectedSnapshotPageId(null);
            setEventsPageFilter(null);
            setPagesSiteFilter(null);
            setMonitoringTargetId(null);
          }
          await loadGlobalData();
          setDataVersion((v) => v + 1);
        }}
      />
    </div>
  );
}
