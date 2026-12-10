"""Isolated FastAPI APIRouter and programmatic scheduler controls for change monitoring."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from contextlib import suppress
from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import normalize_http_url, validate_http_url
from app.object_storage import normalize_object_key

from .analyzer import (
    compare_api_snapshots,
    compare_merkle_hashes,
    compare_structured_entities,
    compare_visual_resources_and_styles,
    detect_layout_changes,
)
from .monitor import ChangeMonitorService, MonitorScheduler
from .storage import (
    ChangedRegion,
    ChangeEvidenceRecord,
    ChangeEventRecord,
    DashboardSummary,
    DiscoveredPageRecord,
    DuplicateSiteError,
    EventSeverity,
    EventStatus,
    EventStatusUpdateRequest,
    MonitorCheckRecord,
    MonitorSettings,
    MonitorStorage,
    MonitorTarget,
    MonitorTargetConfig,
    MonitorVersionRecord,
    PageCategory,
    PageDiscoveryStatus,
    PageMonitoringStatus,
    PageOverviewRecord,
    PageSnapshotRecord,
    PageSnapshotSummary,
    QueueJobStatus,
    RegisteredSite,
    ScanDetailResponse,
    ScanListResponse,
    ScanPageResultRecord,
    ScanQueueSummaryResponse,
    ScanRunRecord,
    ScanStartRequest,
    SemanticChange,
    SiteConfigUpdateRequest,
    SiteDiscoveryRequest,
    SiteDiscoveryStatus,
    SiteRegisterRequest,
)

logger = logging.getLogger(__name__)
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


class MonitorTargetListResponse(BaseModel):
    """Response payload for GET /api/monitor/targets."""

    total: int
    targets: list[MonitorTarget]


class MonitorChecksResponse(BaseModel):
    """Response payload for GET /api/monitor/targets/{target_id}/checks."""

    target_id: str
    total: int
    checks: list[MonitorCheckRecord]


class MonitorVersionsResponse(BaseModel):
    """Response payload for GET /api/monitor/targets/{target_id}/versions."""

    target_id: str
    total: int
    versions: list[MonitorVersionRecord]


class MonitorVersionDetailResponse(BaseModel):
    """Response payload for GET /api/monitor/versions/{version_id}."""

    version: MonitorVersionRecord
    change_classifications: list[str] = Field(default_factory=list)
    changed_regions: list[ChangedRegion] = Field(default_factory=list)
    semantic_changes: list[SemanticChange] = Field(default_factory=list)
    change_summary: dict[str, Any] = Field(default_factory=dict)


class MonitorDeleteResponse(BaseModel):
    """Response payload for DELETE /api/monitor/targets/{target_id}."""

    status: str
    target_id: str


class SiteListResponse(BaseModel):
    """Response payload for GET /api/sites."""

    total: int
    sites: list[RegisteredSite]


class DiscoveredPagesResponse(BaseModel):
    """Response payload for GET /api/sites/{site_id}/pages."""

    site_id: str
    total: int
    pages: list[DiscoveredPageRecord]


class PageSnapshotsHistoryResponse(BaseModel):
    """Response payload for GET /api/pages/{page_id}/snapshots."""

    page_id: str
    total: int
    snapshots: list[PageSnapshotSummary]


class PageComponentsResponse(BaseModel):
    """Response payload for GET /api/pages/{page_id}/components."""

    page_id: str
    snapshot_id: str
    version_number: int
    page_hash: str
    components: list[dict[str, Any]] = Field(default_factory=list)
    entities: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    layout: list[dict[str, Any]] = Field(default_factory=list)


class PageHashesResponse(BaseModel):
    """Response payload for GET /api/pages/{page_id}/hashes."""

    page_id: str
    snapshot_id: str
    version_number: int
    captured_at: str
    page_hash: str
    dom_content_hash: str
    dom_structure_hash: str
    section_hashes: dict[str, str] = Field(default_factory=dict)
    element_hashes: list[dict[str, str]] = Field(default_factory=list)


class ChangeEventListResponse(BaseModel):
    """Response payload for GET /api/events and GET /api/pages/{page_id}/events."""

    total: int
    events: list[ChangeEventRecord]


class PagesOverviewResponse(BaseModel):
    """Paginated response payload for GET /api/pages."""

    total: int
    limit: int
    offset: int
    pages: list[PageOverviewRecord]


class MonitoringClearRequest(BaseModel):
    """Request payload for POST /api/monitoring/clear."""

    scope: Literal["all", "site"] = "all"
    site_id: str | None = None
    delete_registered_sites: bool = False


class MonitoringClearResponse(BaseModel):
    """Response payload for POST /api/monitoring/clear."""

    status: str
    scope: Literal["all", "site"]
    site_id: str | None = None
    deleted_sites: int = 0
    deleted_pages: int = 0
    deleted_targets: int = 0
    deleted_snapshots: int = 0
    deleted_events: int = 0
    deleted_evidence: int = 0
    deleted_artifact_dirs: int = 0
    capture_db_preserved: bool = True


class DatabaseClearRequest(BaseModel):
    """Explicit confirmation payload required by POST /api/database/clear."""

    confirm: bool = False


class DatabaseClearResponse(BaseModel):
    """Response payload for POST /api/database/clear."""

    status: str
    deleted_sites: int = 0
    deleted_pages: int = 0
    deleted_targets: int = 0
    deleted_snapshots: int = 0
    deleted_versions: int = 0
    deleted_checks: int = 0
    deleted_events: int = 0
    deleted_evidence: int = 0
    deleted_scans: int = 0
    deleted_scan_pages: int = 0
    deleted_artifact_dirs: int = 0
    database_preserved: bool = True


class SiteDeleteResponse(BaseModel):
    """Response payload for DELETE /api/sites/{site_id}."""

    status: str
    site_id: str
    deleted_pages: int = 0
    deleted_targets: int = 0
    deleted_snapshots: int = 0
    deleted_events: int = 0
    deleted_evidence: int = 0


class PageDeleteResponse(BaseModel):
    """Response payload for DELETE /api/pages/{page_id}."""

    status: str
    page_id: str
    deleted_snapshots: int = 0
    deleted_events: int = 0
    deleted_evidence: int = 0


class ManualSnapshotCaptureResponse(BaseModel):
    """Response payload for POST /api/pages/{page_id}/capture."""

    capture_status: str
    page_id: str
    site_id: str
    target_id: str
    url: str
    final_url: str
    page_title: str
    captured_at: str
    snapshot_id: str | None = None
    version_number: int | None = None
    page_hash: str | None = None
    meaningful_changes_detected: bool = False
    event_id: str | None = None
    duration_seconds: float = 0.0
    error_details: str | None = None


class EventComparisonResponse(BaseModel):
    """Structured & HTML/DOM comparison payload for GET /api/events/{event_id}/comparison."""

    event: ChangeEventRecord
    previous_snapshot_id: str
    current_snapshot_id: str
    previous_version_number: int
    current_version_number: int
    previous_captured_at: str
    current_captured_at: str
    previous_page_hash: str
    current_page_hash: str
    previous_components: list[dict[str, Any]] = Field(default_factory=list)
    current_components: list[dict[str, Any]] = Field(default_factory=list)
    added_sections: list[str] = Field(default_factory=list)
    removed_sections: list[str] = Field(default_factory=list)
    changed_sections: list[str] = Field(default_factory=list)
    added_elements: list[dict[str, Any]] = Field(default_factory=list)
    removed_elements: list[dict[str, Any]] = Field(default_factory=list)
    modified_elements: list[dict[str, Any]] = Field(default_factory=list)
    entity_changes: list[dict[str, Any]] = Field(default_factory=list)
    layout_diff: dict[str, Any] = Field(default_factory=dict)
    visual_resource_diff: dict[str, Any] = Field(default_factory=dict)
    api_diff: dict[str, Any] = Field(default_factory=dict)
    previous_dom_snippet: str = ""
    current_dom_snippet: str = ""
    unified_dom_diff: list[str] = Field(default_factory=list)


class SnapshotComparisonResponse(BaseModel):
    """Comparison payload between any two historical snapshots of a page."""

    page_id: str
    previous_snapshot_id: str
    current_snapshot_id: str
    previous_version_number: int
    current_version_number: int
    previous_captured_at: str
    current_captured_at: str
    previous_page_hash: str
    current_page_hash: str
    previous_components: list[dict[str, Any]] = Field(default_factory=list)
    current_components: list[dict[str, Any]] = Field(default_factory=list)
    added_sections: list[str] = Field(default_factory=list)
    removed_sections: list[str] = Field(default_factory=list)
    changed_sections: list[str] = Field(default_factory=list)
    added_elements: list[dict[str, Any]] = Field(default_factory=list)
    removed_elements: list[dict[str, Any]] = Field(default_factory=list)
    modified_elements: list[dict[str, Any]] = Field(default_factory=list)
    entity_changes: list[dict[str, Any]] = Field(default_factory=list)
    layout_diff: dict[str, Any] = Field(default_factory=dict)
    visual_resource_diff: dict[str, Any] = Field(default_factory=dict)
    api_diff: dict[str, Any] = Field(default_factory=dict)
    previous_dom_snippet: str = ""
    current_dom_snippet: str = ""
    unified_dom_diff: list[str] = Field(default_factory=list)


class BaselineRestoreResponse(BaseModel):
    """Response payload for POST /api/pages/{page_id}/snapshots/{snapshot_id}/restore."""

    status: str
    page_id: str
    target_id: str
    restored_snapshot_id: str
    restored_version_number: int
    previous_active_version_number: int | None = None


class _MonitorRuntime:
    """Isolated runtime state for change-monitor API calls and optional scheduler control."""

    def __init__(
        self,
        service: ChangeMonitorService | None = None,
        scheduler: MonitorScheduler | None = None,
        settings: MonitorSettings | None = None,
    ) -> None:
        self.settings = settings or (service.settings if service else MonitorSettings())
        self.storage = service.storage if service else MonitorStorage(self.settings)
        self.service = service or ChangeMonitorService(
            storage=self.storage,
            settings=self.settings,
        )
        self.scheduler = scheduler or MonitorScheduler(self.service)
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._discovery_tasks: set[asyncio.Task[Any]] = set()
        self._discovery_tasks_by_site: dict[str, asyncio.Task[Any]] = {}

    def get_semaphore(self) -> asyncio.Semaphore:
        """Return the shared check-concurrency semaphore bound to the active event loop."""
        return self.service.get_check_semaphore()


_default_runtime = _MonitorRuntime()


def start_monitor_scheduler(
    scheduler: MonitorScheduler | None = None,
) -> MonitorScheduler:
    """Programmatically start the isolated MonitorScheduler (never called automatically)."""
    target_scheduler = scheduler or _default_runtime.scheduler
    target_scheduler.start()
    return target_scheduler


async def stop_monitor_scheduler(
    scheduler: MonitorScheduler | None = None,
) -> None:
    """Programmatically stop the isolated MonitorScheduler."""
    target_scheduler = scheduler or _default_runtime.scheduler
    await target_scheduler.stop()


def get_monitor_scheduler_status(
    scheduler: MonitorScheduler | None = None,
) -> dict[str, Any]:
    """Return running state and poll interval for the isolated MonitorScheduler."""
    target_scheduler = scheduler or _default_runtime.scheduler
    task = target_scheduler._task
    running = task is not None and not task.done()
    return {
        "running": running,
        "poll_interval_seconds": target_scheduler.poll_interval_seconds,
    }


def _log_background_task_done(task: asyncio.Task[Any], *, label: str) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Unhandled background %s exception: %s", label, exc, exc_info=exc)


def _validate_safe_id(value: str, label: str) -> str:
    if not _SAFE_ID_RE.match(value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label}.",
        )
    return value


def _delete_target_from_storage(storage: MonitorStorage, target_id: str) -> bool:
    """Delete a target row (cascading versions/checks) and its Neon stored objects."""
    return storage.delete_target(target_id)


def _get_version_by_id(
    storage: MonitorStorage,
    version_id: str,
) -> tuple[MonitorVersionRecord | None, list[SemanticChange]]:
    """Fetch a stored version by version_id and any linked semantic changes from monitor_checks."""
    return storage.get_version_with_changes(version_id)


def create_monitor_router(
    *,
    service: ChangeMonitorService | None = None,
    scheduler: MonitorScheduler | None = None,
    settings: MonitorSettings | None = None,
) -> APIRouter:
    """Build an isolated FastAPI APIRouter wired to ChangeMonitorService and MonitorStorage."""
    runtime = (
        _default_runtime
        if service is None and scheduler is None and settings is None
        else _MonitorRuntime(service=service, scheduler=scheduler, settings=settings)
    )
    api_router = APIRouter(tags=["change-monitor"])

    @api_router.post(
        "/api/monitor/targets",
        response_model=MonitorTarget,
        status_code=status.HTTP_201_CREATED,
    )
    def create_monitor_target(payload: MonitorTargetConfig) -> MonitorTarget:
        """Create or update a monitored website target with SSRF-safe URL validation."""
        if payload.target_id is not None:
            _validate_safe_id(payload.target_id, "target_id")
        try:
            return runtime.service.register_target(payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc

    @api_router.get("/api/monitor/targets", response_model=MonitorTargetListResponse)
    def list_monitor_targets(
        enabled_only: bool = Query(default=False),
    ) -> MonitorTargetListResponse:
        """List registered website monitoring targets."""
        targets = runtime.storage.list_targets(enabled_only=enabled_only)
        return MonitorTargetListResponse(total=len(targets), targets=targets)

    @api_router.get("/api/monitor/targets/{target_id}", response_model=MonitorTarget)
    def get_monitor_target(target_id: str) -> MonitorTarget:
        """Fetch details for a single monitoring target."""
        _validate_safe_id(target_id, "target_id")
        target = runtime.storage.get_target(target_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor target '{target_id}' not found.",
            )
        return target

    @api_router.delete(
        "/api/monitor/targets/{target_id}",
        response_model=MonitorDeleteResponse,
    )
    def delete_monitor_target(target_id: str) -> MonitorDeleteResponse:
        """Delete a monitoring target, its check/version records, and stored artifacts."""
        _validate_safe_id(target_id, "target_id")
        if not _delete_target_from_storage(runtime.storage, target_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor target '{target_id}' not found.",
            )
        return MonitorDeleteResponse(status="deleted", target_id=target_id)

    @api_router.post(
        "/api/monitor/targets/{target_id}/check",
        response_model=MonitorCheckRecord,
    )
    async def run_manual_monitor_check(target_id: str) -> MonitorCheckRecord:
        """Execute an on-demand monitoring check for the specified target."""
        _validate_safe_id(target_id, "target_id")
        if (await asyncio.to_thread(runtime.storage.get_target, target_id)) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor target '{target_id}' not found.",
            )
        async with runtime.get_semaphore():
            try:
                return await runtime.service.run_check(target_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc

    @api_router.get(
        "/api/monitor/targets/{target_id}/checks",
        response_model=MonitorChecksResponse,
    )
    def list_monitor_checks(
        target_id: str,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> MonitorChecksResponse:
        """List monitoring check history for a target."""
        _validate_safe_id(target_id, "target_id")
        if runtime.storage.get_target(target_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor target '{target_id}' not found.",
            )
        checks = runtime.storage.list_checks(target_id, limit=limit)
        return MonitorChecksResponse(target_id=target_id, total=len(checks), checks=checks)

    @api_router.get(
        "/api/monitor/targets/{target_id}/versions",
        response_model=MonitorVersionsResponse,
    )
    def list_monitor_versions(
        target_id: str,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> MonitorVersionsResponse:
        """List saved baseline and changed website versions for a target."""
        _validate_safe_id(target_id, "target_id")
        if runtime.storage.get_target(target_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor target '{target_id}' not found.",
            )
        versions = runtime.storage.list_versions(target_id, limit=limit)
        return MonitorVersionsResponse(
            target_id=target_id,
            total=len(versions),
            versions=versions,
        )

    @api_router.get(
        "/api/monitor/versions/{version_id}",
        response_model=MonitorVersionDetailResponse,
    )
    def get_monitor_version_detail(version_id: str) -> MonitorVersionDetailResponse:
        """Retrieve a specific website version along with its detected changes."""
        _validate_safe_id(version_id, "version_id")
        version, semantic_changes = _get_version_by_id(runtime.storage, version_id)
        if version is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Monitor version '{version_id}' not found.",
            )
        return MonitorVersionDetailResponse(
            version=version,
            change_classifications=version.change_classifications,
            changed_regions=version.changed_regions,
            semantic_changes=semantic_changes,
            change_summary=version.change_summary,
        )

    return api_router


def create_site_router(
    *,
    service: ChangeMonitorService | None = None,
    scheduler: MonitorScheduler | None = None,
    settings: MonitorSettings | None = None,
) -> APIRouter:
    """Build a FastAPI APIRouter for site registration and automatic internal page discovery."""
    runtime = (
        _default_runtime
        if service is None and scheduler is None and settings is None
        else _MonitorRuntime(service=service, scheduler=scheduler, settings=settings)
    )
    site_router = APIRouter(tags=["site-discovery"])

    async def _run_coordinated_mutation(
        *,
        site_id: str | None = None,
        target_ids: list[str] | None = None,
        fn: Any,
    ) -> Any:
        """Invalidate inflight tasks, stop scheduler/discovery quickly, and run DB/disk mutation off the event loop."""
        runtime.service.invalidate_inflight(site_id=site_id, target_ids=target_ids)
        was_running = get_monitor_scheduler_status(runtime.scheduler)["running"]
        if was_running:
            await runtime.scheduler.stop(timeout_seconds=0.4)

        try:
            tasks_to_cancel: list[asyncio.Task[Any]] = []
            if site_id is not None:
                task = runtime._discovery_tasks_by_site.get(site_id)
                if task is not None and not task.done():
                    tasks_to_cancel.append(task)
            else:
                tasks_to_cancel = [t for t in list(runtime._discovery_tasks) if not t.done()]

            for task in tasks_to_cancel:
                task.cancel()
            if tasks_to_cancel:
                with suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.gather(*tasks_to_cancel, return_exceptions=True),
                        timeout=0.4,
                    )

            return await asyncio.to_thread(fn)
        finally:
            if was_running:
                runtime.scheduler.start()

    @site_router.post(
        "/api/sites",
        response_model=RegisteredSite,
        status_code=status.HTTP_201_CREATED,
    )
    def register_site_endpoint(payload: SiteRegisterRequest) -> RegisteredSite:
        """Register a website URL for automatic internal page discovery."""
        try:
            return runtime.storage.register_site(payload)
        except DuplicateSiteError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc

    @site_router.get(
        "/api/sites",
        response_model=SiteListResponse,
    )
    def list_sites_endpoint() -> SiteListResponse:
        """List registered websites."""
        sites = runtime.storage.list_sites()
        return SiteListResponse(total=len(sites), sites=sites)

    @site_router.get(
        "/api/sites/{site_id}",
        response_model=RegisteredSite,
    )
    def get_site_endpoint(site_id: str) -> RegisteredSite:
        """Retrieve details for a registered website."""
        _validate_safe_id(site_id, "site_id")
        site = runtime.storage.get_site(site_id)
        if site is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        return site

    @site_router.patch(
        "/api/sites/{site_id}",
        response_model=RegisteredSite,
    )
    def update_site_config_endpoint(
        site_id: str,
        payload: SiteConfigUpdateRequest,
    ) -> RegisteredSite:
        """Update centralized configuration for a registered website."""
        _validate_safe_id(site_id, "site_id")
        try:
            updated = runtime.storage.update_site_config(site_id, payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        return updated

    @site_router.post(
        "/api/sites/{site_id}/discover",
        response_model=SiteDiscoveryStatus,
    )
    async def start_site_discovery_endpoint(
        site_id: str,
        payload: SiteDiscoveryRequest | None = Body(default=None),
    ) -> SiteDiscoveryStatus:
        """Start automatic Sitemap + Playwright discovery of internal pages for a registered website."""
        _validate_safe_id(site_id, "site_id")
        site = await asyncio.to_thread(runtime.storage.get_site, site_id)
        if site is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        if site.status == "discovering":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Discovery is already running for site '{site_id}'.",
            )

        req = payload or SiteDiscoveryRequest()
        if req.background:
            await asyncio.to_thread(
                runtime.storage.update_site_discovery_state,
                site_id,
                status="discovering",
                sitemap_url=req.sitemap_url,
                crawl_depth=req.crawl_depth,
                max_pages=req.max_pages,
                monitor_interval_seconds=req.monitor_interval_seconds,
                monitoring_scope=req.monitoring_scope,
                discover_api_endpoints=req.discover_api_endpoints,
                discovery_started_at=site.discovery_started_at,
                discovery_completed_at=None,
                discovery_error=None,
            )
            task = asyncio.create_task(
                runtime.service.discover_site(
                    site_id,
                    sitemap_url=req.sitemap_url,
                    crawl_depth=req.crawl_depth,
                    max_pages=req.max_pages,
                    monitor_interval_seconds=req.monitor_interval_seconds,
                    monitoring_scope=req.monitoring_scope,
                    discover_api_endpoints=req.discover_api_endpoints,
                    register_for_monitoring=req.register_for_monitoring,
                )
            )
            runtime._discovery_tasks.add(task)
            runtime._discovery_tasks_by_site[site_id] = task
            task.add_done_callback(runtime._discovery_tasks.discard)
            task.add_done_callback(
                lambda done_task, sid=site_id: _log_background_task_done(
                    done_task, label=f"discovery({sid})"
                )
            )
            task.add_done_callback(
                lambda done_task, sid=site_id: (
                    runtime._discovery_tasks_by_site.pop(sid, None)
                    if runtime._discovery_tasks_by_site.get(sid) is done_task
                    else None
                )
            )
            status_obj = await asyncio.to_thread(runtime.storage.get_site_discovery_status, site_id)
            assert status_obj is not None
            return status_obj

        return await runtime.service.discover_site(
            site_id,
            sitemap_url=req.sitemap_url,
            crawl_depth=req.crawl_depth,
            max_pages=req.max_pages,
            monitor_interval_seconds=req.monitor_interval_seconds,
            monitoring_scope=req.monitoring_scope,
            discover_api_endpoints=req.discover_api_endpoints,
            register_for_monitoring=req.register_for_monitoring,
        )

    @site_router.get(
        "/api/sites/{site_id}/pages",
        response_model=DiscoveredPagesResponse,
    )
    def list_discovered_pages_endpoint(site_id: str) -> DiscoveredPagesResponse:
        """List discovered internal pages for a registered website."""
        _validate_safe_id(site_id, "site_id")
        if runtime.storage.get_site(site_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        pages = runtime.storage.list_discovered_pages(site_id)
        return DiscoveredPagesResponse(site_id=site_id, total=len(pages), pages=pages)

    @site_router.get(
        "/api/sites/{site_id}/discovery",
        response_model=SiteDiscoveryStatus,
    )
    def get_site_discovery_status_endpoint(site_id: str) -> SiteDiscoveryStatus:
        """Return discovery progress and counts for a registered website."""
        _validate_safe_id(site_id, "site_id")
        status_obj = runtime.storage.get_site_discovery_status(site_id)
        if status_obj is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        return status_obj

    def _resolve_latest_or_by_id(page_id: str, snapshot_id: str | None = None) -> PageSnapshotRecord:
        _validate_safe_id(page_id, "page_id")
        if runtime.storage.resolve_page_or_target(page_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Page '{page_id}' not found.",
            )
        if snapshot_id is not None:
            _validate_safe_id(snapshot_id, "snapshot_id")
            snap = runtime.storage.get_page_snapshot_by_id(snapshot_id)
            if snap is None or (snap.page_id != page_id and snap.target_id != page_id):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Snapshot '{snapshot_id}' not found for page '{page_id}'.",
                )
            return snap
        snap = runtime.storage.get_latest_page_snapshot(page_id)
        if snap is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No snapshots captured yet for page '{page_id}'.",
            )
        return snap

    @site_router.get(
        "/api/pages/{page_id}/snapshot",
        response_model=PageSnapshotRecord,
        tags=["dom-snapshots"],
    )
    def get_latest_page_snapshot_endpoint(page_id: str) -> PageSnapshotRecord:
        """Retrieve the latest Phase 3 DOM snapshot for a page."""
        return _resolve_latest_or_by_id(page_id)

    @site_router.get(
        "/api/pages/{page_id}/snapshots",
        response_model=PageSnapshotsHistoryResponse,
        tags=["dom-snapshots"],
    )
    def list_page_snapshots_endpoint(
        page_id: str,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> PageSnapshotsHistoryResponse:
        """Retrieve Phase 3 DOM snapshot history for a page."""
        _validate_safe_id(page_id, "page_id")
        if runtime.storage.resolve_page_or_target(page_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Page '{page_id}' not found.",
            )
        snapshots = runtime.storage.list_page_snapshots(page_id, limit=limit)
        return PageSnapshotsHistoryResponse(
            page_id=page_id,
            total=len(snapshots),
            snapshots=snapshots,
        )

    @site_router.get(
        "/api/pages/{page_id}/components",
        response_model=PageComponentsResponse,
        tags=["dom-snapshots"],
    )
    def get_page_components_endpoint(
        page_id: str,
        snapshot_id: str | None = Query(default=None),
    ) -> PageComponentsResponse:
        """Inspect extracted components, structured entities, and layout metadata for a page."""
        snap = _resolve_latest_or_by_id(page_id, snapshot_id=snapshot_id)
        return PageComponentsResponse(
            page_id=snap.page_id,
            snapshot_id=snap.snapshot_id,
            version_number=snap.version_number,
            page_hash=snap.page_hash,
            components=snap.components,
            entities=snap.entities,
            layout=snap.layout,
        )

    @site_router.get(
        "/api/pages/{page_id}/hashes",
        response_model=PageHashesResponse,
        tags=["dom-snapshots"],
    )
    def get_page_hashes_endpoint(
        page_id: str,
        snapshot_id: str | None = Query(default=None),
    ) -> PageHashesResponse:
        """View hierarchical Merkle hashes (element, section, and page-level) for a page."""
        snap = _resolve_latest_or_by_id(page_id, snapshot_id=snapshot_id)
        return PageHashesResponse(
            page_id=snap.page_id,
            snapshot_id=snap.snapshot_id,
            version_number=snap.version_number,
            captured_at=snap.captured_at,
            page_hash=snap.page_hash,
            dom_content_hash=snap.dom_content_hash,
            dom_structure_hash=snap.dom_structure_hash,
            section_hashes=snap.section_hashes,
            element_hashes=snap.element_hashes,
        )

    @site_router.get(
        "/api/events",
        response_model=ChangeEventListResponse,
        tags=["change-events"],
    )
    def list_change_events_endpoint(
        site_id: str | None = Query(default=None),
        page_id: str | None = Query(default=None),
        severity: EventSeverity | None = Query(default=None),
        event_status: EventStatus | None = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> ChangeEventListResponse:
        """List detected change events with optional site, page, severity, and status filters."""
        if site_id is not None:
            _validate_safe_id(site_id, "site_id")
        if page_id is not None:
            _validate_safe_id(page_id, "page_id")
        events = runtime.storage.list_change_events(
            site_id=site_id,
            page_id=page_id,
            severity=severity,
            status=event_status,
            limit=limit,
            offset=offset,
        )
        return ChangeEventListResponse(total=len(events), events=events)

    @site_router.get(
        "/api/events/{event_id}",
        response_model=ChangeEventRecord,
        tags=["change-events"],
    )
    def get_change_event_endpoint(event_id: str) -> ChangeEventRecord:
        """Retrieve details for a single change event."""
        _validate_safe_id(event_id, "event_id")
        event = runtime.storage.get_change_event(event_id)
        if event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Change event '{event_id}' not found.",
            )
        return event

    @site_router.get(
        "/api/pages/{page_id}/events",
        response_model=ChangeEventListResponse,
        tags=["change-events"],
    )
    def list_page_events_endpoint(
        page_id: str,
        severity: EventSeverity | None = Query(default=None),
        event_status: EventStatus | None = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> ChangeEventListResponse:
        """Retrieve detected change events for a particular page."""
        _validate_safe_id(page_id, "page_id")
        if runtime.storage.resolve_page_or_target(page_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Page '{page_id}' not found.",
            )
        events = runtime.storage.list_change_events(
            page_id=page_id,
            severity=severity,
            status=event_status,
            limit=limit,
            offset=offset,
        )
        return ChangeEventListResponse(total=len(events), events=events)

    @site_router.patch(
        "/api/events/{event_id}/status",
        response_model=ChangeEventRecord,
        tags=["change-events"],
    )
    def update_change_event_status_endpoint(
        event_id: str,
        payload: EventStatusUpdateRequest,
    ) -> ChangeEventRecord:
        """Update the workflow status of a change event."""
        _validate_safe_id(event_id, "event_id")
        updated = runtime.storage.update_change_event_status(event_id, payload.status)
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Change event '{event_id}' not found.",
            )
        return updated

    def _get_event_evidence_or_404(event_id: str) -> ChangeEvidenceRecord:
        _validate_safe_id(event_id, "event_id")
        if runtime.storage.get_change_event(event_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Change event '{event_id}' not found.",
            )
        evidence = runtime.storage.get_change_evidence_by_event(event_id)
        if evidence is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Evidence for event '{event_id}' not found.",
            )
        return evidence

    def _serve_evidence_png(event_id: str, kind: str, download: bool) -> Response:
        evidence = _get_event_evidence_or_404(event_id)
        path_map = {
            "before": evidence.before_screenshot_path,
            "after": evidence.after_screenshot_path,
            "diff": evidence.diff_screenshot_path,
        }
        stored_path = path_map.get(kind)
        if not stored_path:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{kind.title()} screenshot is unavailable for event '{event_id}'.",
            )

        try:
            key = normalize_object_key(stored_path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{kind.title()} screenshot file not found for event '{event_id}'.",
            ) from exc

        allowed_names = {f"{kind}.png"}
        if kind in {"before", "after"}:
            allowed_names.add("screenshot.png")
        key_name = PurePosixPath(key).name
        if not key.startswith("targets/") or key_name not in allowed_names:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{kind.title()} screenshot file not found for event '{event_id}'.",
            )

        png_bytes = runtime.storage.load_artifact_bytes(key)
        if not png_bytes:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{kind.title()} screenshot file not found for event '{event_id}'.",
            )

        headers = (
            {"Content-Disposition": f'attachment; filename="{event_id}_{kind}.png"'}
            if download
            else None
        )
        return Response(content=png_bytes, media_type="image/png", headers=headers)

    @site_router.get(
        "/api/events/{event_id}/evidence",
        response_model=ChangeEvidenceRecord,
        tags=["change-evidence"],
    )
    def get_event_evidence_endpoint(event_id: str) -> ChangeEvidenceRecord:
        """Retrieve screenshot evidence metadata for a change event."""
        return _get_event_evidence_or_404(event_id)

    @site_router.get(
        "/api/events/{event_id}/evidence/before",
        tags=["change-evidence"],
    )
    def get_event_before_screenshot_endpoint(
        event_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        """Serve the before-change screenshot PNG for an event."""
        return _serve_evidence_png(event_id, "before", download)

    @site_router.get(
        "/api/events/{event_id}/evidence/after",
        tags=["change-evidence"],
    )
    def get_event_after_screenshot_endpoint(
        event_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        """Serve the after-change screenshot PNG for an event."""
        return _serve_evidence_png(event_id, "after", download)

    @site_router.get(
        "/api/events/{event_id}/evidence/diff",
        tags=["change-evidence"],
    )
    def get_event_diff_screenshot_endpoint(
        event_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        """Serve the visual difference screenshot PNG for an event."""
        return _serve_evidence_png(event_id, "diff", download)

    @site_router.get(
        "/api/dashboard/summary",
        response_model=DashboardSummary,
        tags=["dashboard"],
    )
    def get_dashboard_summary_endpoint() -> DashboardSummary:
        """Return aggregated counts and recent monitoring/event activity."""
        return runtime.storage.get_dashboard_summary()

    @site_router.get(
        "/api/pages",
        response_model=PagesOverviewResponse,
        tags=["site-discovery"],
    )
    def list_pages_overview_endpoint(
        site_id: str | None = Query(default=None),
        discovery_status: PageDiscoveryStatus | None = Query(default=None),
        page_category: PageCategory | None = Query(default=None),
        monitoring_status: PageMonitoringStatus | None = Query(default=None),
        search: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> PagesOverviewResponse:
        """List discovered pages across sites with category, monitoring, snapshot, and event summaries."""
        if site_id is not None:
            _validate_safe_id(site_id, "site_id")
        total, pages = runtime.storage.list_pages_overview(
            site_id=site_id,
            discovery_status=discovery_status,
            page_category=page_category,
            monitoring_status=monitoring_status,
            search=search,
            limit=limit,
            offset=offset,
        )
        return PagesOverviewResponse(
            total=total,
            limit=limit,
            offset=offset,
            pages=pages,
        )

    @site_router.delete(
        "/api/sites/{site_id}",
        response_model=SiteDeleteResponse,
        tags=["site-discovery"],
    )
    async def delete_site_endpoint(site_id: str) -> SiteDeleteResponse:
        """Delete a registered website and all related monitoring data and artifacts."""
        _validate_safe_id(site_id, "site_id")
        if runtime.storage.get_site(site_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        site_target_ids = [
            p.monitor_target_id
            for p in runtime.storage.list_discovered_pages(site_id)
            if p.monitor_target_id
        ]
        deleted = await _run_coordinated_mutation(
            site_id=site_id,
            target_ids=site_target_ids,
            fn=lambda: runtime.storage.delete_site(site_id),
        )
        if deleted is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Registered site '{site_id}' not found.",
            )
        return SiteDeleteResponse(
            status="deleted",
            site_id=site_id,
            deleted_pages=deleted["deleted_pages"],
            deleted_targets=deleted["deleted_targets"],
            deleted_snapshots=deleted["deleted_snapshots"],
            deleted_events=deleted["deleted_events"],
            deleted_evidence=deleted["deleted_evidence"],
        )

    @site_router.delete(
        "/api/pages/{page_id}",
        response_model=PageDeleteResponse,
        tags=["site-discovery"],
    )
    async def delete_page_endpoint(page_id: str) -> PageDeleteResponse:
        """Delete a discovered page, safely coordinating any active monitoring check."""
        _validate_safe_id(page_id, "page_id")
        page = runtime.storage.get_discovered_page(page_id)
        if page is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Discovered page '{page_id}' not found.",
            )
        active_task = runtime._discovery_tasks_by_site.get(page.site_id)
        if active_task is not None and not active_task.done():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete a page while discovery is actively running for its website.",
            )

        if page.monitor_target_id:
            runtime.service.invalidate_inflight(target_ids=[page.monitor_target_id])
        deleted = await asyncio.to_thread(runtime.storage.delete_discovered_page, page_id)

        if deleted is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Discovered page '{page_id}' not found.",
            )
        return PageDeleteResponse(
            status="deleted",
            page_id=page_id,
            deleted_snapshots=deleted["deleted_snapshots"],
            deleted_events=deleted["deleted_events"],
            deleted_evidence=deleted["deleted_evidence"],
        )

    @site_router.post(
        "/api/monitoring/clear",
        response_model=MonitoringClearResponse,
        tags=["dashboard"],
    )
    async def clear_monitoring_data_endpoint(
        payload: MonitoringClearRequest,
    ) -> MonitoringClearResponse:
        """Clear monitoring data (all or one selected website) without touching executions.db."""
        if payload.scope == "site":
            if not payload.site_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="site_id is required when scope is 'site'.",
                )
            _validate_safe_id(payload.site_id, "site_id")
            if runtime.storage.get_site(payload.site_id) is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Registered site '{payload.site_id}' not found.",
                )
            target_ids = [
                p.monitor_target_id
                for p in runtime.storage.list_discovered_pages(payload.site_id)
                if p.monitor_target_id
            ]
        else:
            target_ids = None

        counts = await _run_coordinated_mutation(
            site_id=payload.site_id if payload.scope == "site" else None,
            target_ids=target_ids,
            fn=lambda: runtime.storage.clear_monitoring_data(
                site_id=payload.site_id if payload.scope == "site" else None,
                delete_registered_sites=payload.delete_registered_sites,
            ),
        )
        return MonitoringClearResponse(
            status="cleared",
            scope=payload.scope,
            site_id=payload.site_id if payload.scope == "site" else None,
            deleted_sites=counts["deleted_sites"],
            deleted_pages=counts["deleted_pages"],
            deleted_targets=counts["deleted_targets"],
            deleted_snapshots=counts["deleted_snapshots"],
            deleted_events=counts["deleted_events"],
            deleted_evidence=counts["deleted_evidence"],
            deleted_artifact_dirs=counts["deleted_artifact_dirs"],
            capture_db_preserved=True,
        )

    @site_router.post(
        "/api/database/clear",
        response_model=DatabaseClearResponse,
        tags=["dashboard"],
    )
    async def clear_database_endpoint(
        payload: DatabaseClearRequest | None = Body(default=None),
    ) -> DatabaseClearResponse:
        """Transactionally clear all monitoring records, scan history, baselines, and stored artifacts."""
        if payload is None or not payload.confirm:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Explicit confirmation (confirm=true) is required to clear the database.",
            )

        counts = await _run_coordinated_mutation(
            site_id=None,
            target_ids=None,
            fn=lambda: runtime.storage.clear_monitoring_data(
                site_id=None,
                delete_registered_sites=True,
            ),
        )
        return DatabaseClearResponse(
            status="cleared",
            deleted_sites=counts.get("deleted_sites", 0),
            deleted_pages=counts.get("deleted_pages", 0),
            deleted_targets=counts.get("deleted_targets", 0),
            deleted_snapshots=counts.get("deleted_snapshots", 0),
            deleted_versions=counts.get("deleted_versions", 0),
            deleted_checks=counts.get("deleted_checks", 0),
            deleted_events=counts.get("deleted_events", 0),
            deleted_evidence=counts.get("deleted_evidence", 0),
            deleted_scans=counts.get("deleted_scans", 0),
            deleted_scan_pages=counts.get("deleted_scan_pages", 0),
            deleted_artifact_dirs=counts.get("deleted_artifact_dirs", 0),
            database_preserved=True,
        )

    @site_router.post(
        "/api/pages/{page_id}/capture",
        response_model=ManualSnapshotCaptureResponse,
        tags=["dom-snapshots"],
    )
    async def capture_page_snapshot_endpoint(page_id: str) -> ManualSnapshotCaptureResponse:
        """Capture a snapshot for a discovered page using the Playwright monitoring pipeline."""
        _validate_safe_id(page_id, "page_id")

        def _prepare_target() -> tuple[DiscoveredPageRecord, MonitorTarget]:
            page_obj = runtime.storage.get_discovered_page(page_id)
            if page_obj is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Discovered page '{page_id}' not found.",
                )
            site_obj = runtime.storage.get_site(page_obj.site_id)
            if site_obj is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Parent site '{page_obj.site_id}' not found.",
                )
            tid = page_obj.monitor_target_id
            tgt = runtime.storage.get_target(tid) if tid else None
            if tgt is None:
                existing_target = runtime.storage.get_target_by_url(page_obj.url)
                if existing_target is not None:
                    tgt = existing_target
                else:
                    tgt = runtime.service.register_target(
                        MonitorTargetConfig(
                            url=page_obj.url,
                            name=page_obj.title or page_obj.url,
                            interval_preset="custom",
                            custom_interval_seconds=site_obj.monitor_interval_seconds,
                            allow_private_urls=site_obj.allow_private_urls,
                            enabled=True,
                        )
                    )
                runtime.storage.link_page_target(page_id, tgt.target_id)
            return page_obj, tgt

        page, target = await asyncio.to_thread(_prepare_target)

        async with runtime.get_semaphore():
            try:
                check_record = await runtime.service.run_check(target.target_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc

        def _load_after_check() -> tuple[PageSnapshotRecord | None, str | None]:
            snap = runtime.storage.get_latest_page_snapshot(page_id)
            ev_id: str | None = None
            if snap is not None and check_record.status == "changed":
                recent_events = runtime.storage.list_change_events(page_id=page_id, limit=5, offset=0)
                for ev in recent_events:
                    if ev.current_snapshot_id == snap.snapshot_id:
                        ev_id = ev.event_id
                        break
            return snap, ev_id

        latest_snap, matched_event_id = await asyncio.to_thread(_load_after_check)

        return ManualSnapshotCaptureResponse(
            capture_status=check_record.status,
            page_id=page_id,
            site_id=page.site_id,
            target_id=target.target_id,
            url=check_record.url,
            final_url=check_record.final_url or check_record.url,
            page_title=check_record.page_title or page.title or check_record.url,
            captured_at=latest_snap.captured_at if latest_snap else check_record.checked_at,
            snapshot_id=latest_snap.snapshot_id if latest_snap else None,
            version_number=latest_snap.version_number if latest_snap else None,
            page_hash=latest_snap.page_hash if latest_snap else None,
            meaningful_changes_detected=check_record.status == "changed",
            event_id=matched_event_id,
            duration_seconds=check_record.duration_seconds,
            error_details=check_record.error_details,
        )

    @site_router.get(
        "/api/snapshots/{snapshot_id}/screenshot",
        tags=["dom-snapshots"],
    )
    def get_snapshot_screenshot_endpoint(
        snapshot_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        """Serve the stored PNG screenshot associated with a Phase 3 page snapshot."""
        _validate_safe_id(snapshot_id, "snapshot_id")
        snap = runtime.storage.get_page_snapshot_by_id(snapshot_id)
        if snap is None or not snap.screenshot_path:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Screenshot not available for snapshot '{snapshot_id}'.",
            )
        try:
            key = normalize_object_key(snap.screenshot_path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Screenshot file missing for snapshot '{snapshot_id}'.",
            ) from exc

        if not key.startswith("targets/") or PurePosixPath(key).suffix.lower() != ".png":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Screenshot file missing for snapshot '{snapshot_id}'.",
            )
        png_bytes = runtime.storage.load_artifact_bytes(key)
        if not png_bytes:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Screenshot file missing for snapshot '{snapshot_id}'.",
            )
        headers = (
            {"Content-Disposition": f'attachment; filename="snapshot_{snap.version_number}.png"'}
            if download
            else None
        )
        return Response(content=png_bytes, media_type="image/png", headers=headers)

    def _build_snapshot_comparison_dict(
        prev_snap: PageSnapshotRecord,
        curr_snap: PageSnapshotRecord,
    ) -> dict[str, Any]:
        merkle_diff = compare_merkle_hashes(prev_snap, curr_snap)
        entity_changes = compare_structured_entities(prev_snap, curr_snap)
        layout_diff = detect_layout_changes(
            prev_snap,
            curr_snap,
            position_threshold_px=runtime.settings.layout_position_threshold_px,
            size_threshold_px=runtime.settings.layout_size_threshold_px,
            major_shift_ratio=runtime.settings.layout_major_shift_ratio,
        )
        visual_resource_diff = compare_visual_resources_and_styles(prev_snap, curr_snap)
        api_diff = compare_api_snapshots(prev_snap, curr_snap)

        prev_dom_text = ""
        curr_dom_text = ""
        try:
            prev_dom_text = str(runtime.storage.load_normalized_dom(prev_snap).get("normalized_dom") or "")
        except OSError:
            prev_dom_text = ""
        try:
            curr_dom_text = str(runtime.storage.load_normalized_dom(curr_snap).get("normalized_dom") or "")
        except OSError:
            curr_dom_text = ""

        unified = list(
            difflib.unified_diff(
                prev_dom_text.splitlines(),
                curr_dom_text.splitlines(),
                fromfile=f"snapshot_v{prev_snap.version_number}",
                tofile=f"snapshot_v{curr_snap.version_number}",
                lineterm="",
                n=2,
            )
        )[:300]

        elem_diff = merkle_diff.get("element_diff") or {}
        added_elems: list[dict[str, Any]] = [
            *[{"source": "dom_element", **x} for x in elem_diff.get("added_elements", [])[:40]],
            *[{"source": "layout", **x} for x in layout_diff.get("added_elements", [])[:40]],
        ]
        removed_elems: list[dict[str, Any]] = [
            *[{"source": "dom_element", **x} for x in elem_diff.get("removed_elements", [])[:40]],
            *[{"source": "layout", **x} for x in layout_diff.get("removed_elements", [])[:40]],
        ]
        modified_elems: list[dict[str, Any]] = [
            *[{"source": "dom_element", **x} for x in elem_diff.get("modified_elements", [])[:40]],
        ]
        return {
            "previous_snapshot_id": prev_snap.snapshot_id,
            "current_snapshot_id": curr_snap.snapshot_id,
            "previous_version_number": prev_snap.version_number,
            "current_version_number": curr_snap.version_number,
            "previous_captured_at": prev_snap.captured_at,
            "current_captured_at": curr_snap.captured_at,
            "previous_page_hash": prev_snap.page_hash,
            "current_page_hash": curr_snap.page_hash,
            "previous_components": prev_snap.components,
            "current_components": curr_snap.components,
            "added_sections": list(merkle_diff.get("added_sections", [])),
            "removed_sections": list(merkle_diff.get("removed_sections", [])),
            "changed_sections": list(merkle_diff.get("changed_sections", [])),
            "added_elements": added_elems,
            "removed_elements": removed_elems,
            "modified_elements": modified_elems,
            "entity_changes": entity_changes,
            "layout_diff": layout_diff,
            "visual_resource_diff": visual_resource_diff,
            "api_diff": api_diff,
            "previous_dom_snippet": prev_dom_text[:12000],
            "current_dom_snippet": curr_dom_text[:12000],
            "unified_dom_diff": unified,
        }

    @site_router.get(
        "/api/pages/{page_id}/snapshots/compare",
        response_model=SnapshotComparisonResponse,
        tags=["dom-snapshots"],
    )
    def compare_page_snapshots_endpoint(
        page_id: str,
        from_snapshot_id: str = Query(...),
        to_snapshot_id: str = Query(...),
    ) -> SnapshotComparisonResponse:
        """Compare any two historical snapshot versions belonging to a page."""
        _validate_safe_id(page_id, "page_id")
        _validate_safe_id(from_snapshot_id, "from_snapshot_id")
        _validate_safe_id(to_snapshot_id, "to_snapshot_id")
        resolved = runtime.storage.resolve_page_or_target(page_id)
        if resolved is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Page '{page_id}' not found.",
            )
        _, resolved_page_id, resolved_target_id = resolved
        prev_snap = runtime.storage.get_page_snapshot_by_id(from_snapshot_id)
        curr_snap = runtime.storage.get_page_snapshot_by_id(to_snapshot_id)
        for snap, sid in ((prev_snap, from_snapshot_id), (curr_snap, to_snapshot_id)):
            if snap is None or (
                snap.page_id != resolved_page_id and snap.target_id != resolved_target_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Snapshot '{sid}' not found for page '{page_id}'.",
                )
        assert prev_snap is not None and curr_snap is not None
        return SnapshotComparisonResponse(
            page_id=resolved_page_id,
            **_build_snapshot_comparison_dict(prev_snap, curr_snap),
        )

    @site_router.post(
        "/api/pages/{page_id}/snapshots/{snapshot_id}/restore",
        response_model=BaselineRestoreResponse,
        tags=["dom-snapshots"],
    )
    def restore_page_baseline_endpoint(
        page_id: str,
        snapshot_id: str,
    ) -> BaselineRestoreResponse:
        """Restore a historical snapshot version as the active comparison baseline without deleting history."""
        _validate_safe_id(page_id, "page_id")
        _validate_safe_id(snapshot_id, "snapshot_id")
        try:
            restored, prev_active = runtime.storage.restore_page_baseline(page_id, snapshot_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        return BaselineRestoreResponse(
            status="restored",
            page_id=restored.page_id,
            target_id=restored.target_id,
            restored_snapshot_id=restored.snapshot_id,
            restored_version_number=restored.version_number,
            previous_active_version_number=prev_active,
        )

    @site_router.get(
        "/api/scans",
        response_model=ScanListResponse,
        tags=["scans"],
    )
    def list_scans_endpoint(
        site_id: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> ScanListResponse:
        """List website scan runs newest first, optionally filtered by website."""
        if site_id is not None:
            _validate_safe_id(site_id, "site_id")
        scans = runtime.storage.list_scan_runs(site_id=site_id, limit=limit)
        return ScanListResponse(total=len(scans), scans=scans)

    @site_router.get(
        "/api/queue",
        response_model=ScanQueueSummaryResponse,
        tags=["scans"],
    )
    def list_scan_queue_endpoint(
        site_id: str | None = Query(default=None),
        scan_id: str | None = Query(default=None),
        job_status: QueueJobStatus | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=0, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> ScanQueueSummaryResponse:
        """Return Neon PostgreSQL Scan Queue counts and jobs (pending/running/completed/failed/retrying)."""
        if site_id is not None:
            _validate_safe_id(site_id, "site_id")
        if scan_id is not None:
            _validate_safe_id(scan_id, "scan_id")
        return runtime.storage.list_scan_queue(
            site_id=site_id,
            scan_id=scan_id,
            status=job_status,
            limit=limit,
            offset=offset,
        )

    @site_router.post(
        "/api/scans",
        response_model=ScanRunRecord,
        status_code=status.HTTP_201_CREATED,
        tags=["scans"],
    )
    async def start_scan_endpoint(payload: ScanStartRequest) -> ScanRunRecord:
        """Start a scan-based website crawl + change comparison workflow."""
        try:
            validated = await asyncio.to_thread(
                validate_http_url,
                payload.url,
                allow_private=runtime.settings.allow_private_urls,
            )
            norm_url = normalize_http_url(validated) or validated
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        def _create_scan_sync() -> ScanRunRecord:
            existing_site = runtime.storage.get_site_by_base_url(norm_url)
            if existing_site is not None and any(
                v is not None
                for v in (
                    payload.crawl_depth,
                    payload.sitemap_url,
                    payload.monitoring_scope,
                    payload.discover_api_endpoints,
                    payload.monitor_interval_seconds,
                )
            ):
                existing_site = runtime.storage.update_site_config(
                    existing_site.site_id,
                    SiteConfigUpdateRequest(
                        sitemap_url=payload.sitemap_url,
                        crawl_depth=payload.crawl_depth,
                        max_pages=payload.max_pages,
                        monitor_interval_seconds=payload.monitor_interval_seconds,
                        monitoring_scope=payload.monitoring_scope,
                        discover_api_endpoints=payload.discover_api_endpoints,
                    ),
                )
            elif existing_site is None:
                existing_site = runtime.storage.register_site(
                    SiteRegisterRequest(
                        url=norm_url,
                        sitemap_url=payload.sitemap_url,
                        crawl_depth=payload.crawl_depth if payload.crawl_depth is not None else 6,
                        max_pages=payload.max_pages,
                        monitor_interval_seconds=(
                            payload.monitor_interval_seconds
                            if payload.monitor_interval_seconds is not None
                            else 60
                        ),
                        monitoring_scope=payload.monitoring_scope or "same_domain",
                        discover_api_endpoints=bool(payload.discover_api_endpoints),
                        allow_private_urls=runtime.settings.allow_private_urls,
                    )
                )

            site_id = existing_site.site_id if existing_site else None
            prev_scan = runtime.storage.get_latest_successful_scan(site_id=site_id, url=norm_url)
            has_prior_snapshots = runtime.storage.site_has_snapshots(site_id=site_id, url=norm_url)
            is_initial = prev_scan is None and not has_prior_snapshots
            baseline_desc = (
                "Initial baseline created" if is_initial else "Previous successful capture"
            )
            return runtime.storage.create_scan_run(
                url=norm_url,
                max_pages=payload.max_pages,
                compare_against="initial" if is_initial else "previous_scan",
                include_summary=payload.include_summary,
                include_screenshots=payload.include_screenshots,
                site_id=site_id,
                is_baseline=is_initial,
                previous_scan_id=prev_scan.scan_id if prev_scan else None,
                previous_scan_number=prev_scan.scan_number if prev_scan else None,
                baseline_scan_id=(
                    (prev_scan.baseline_scan_id or prev_scan.scan_id)
                    if prev_scan is not None
                    else None
                ),
                baseline_description=baseline_desc,
            )

        try:
            scan = await asyncio.to_thread(_create_scan_sync)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        task = asyncio.create_task(runtime.service.run_site_scan(scan.scan_id))
        runtime._discovery_tasks.add(task)
        task.add_done_callback(runtime._discovery_tasks.discard)
        task.add_done_callback(
            lambda done_task, sid=scan.scan_id: _log_background_task_done(
                done_task, label=f"site_scan({sid})"
            )
        )
        return scan

    @site_router.get(
        "/api/scans/{scan_id}",
        response_model=ScanDetailResponse,
        tags=["scans"],
    )
    def get_scan_detail_endpoint(scan_id: str) -> ScanDetailResponse:
        """Fetch a scan run summary and all scanned page comparison results."""
        _validate_safe_id(scan_id, "scan_id")
        scan = runtime.storage.get_scan_run(scan_id)
        if scan is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Scan '{scan_id}' not found.",
            )
        pages = runtime.storage.list_scan_page_results(scan_id)
        return ScanDetailResponse(scan=scan, pages=pages)

    @site_router.delete(
        "/api/scans/{scan_id}",
        tags=["scans"],
    )
    def delete_scan_history_endpoint(scan_id: str) -> dict[str, Any]:
        """Remove a scan entry from Scan History without deleting snapshots or site history."""
        _validate_safe_id(scan_id, "scan_id")
        deleted = runtime.storage.delete_scan_run(scan_id)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Scan '{scan_id}' not found.",
            )
        return {"status": "deleted", "scan_id": scan_id}

    @site_router.get(
        "/api/events/{event_id}/comparison",
        response_model=EventComparisonResponse,
        tags=["change-events"],
    )
    def get_event_comparison_endpoint(event_id: str) -> EventComparisonResponse:
        """Return structured HTML/DOM, component, entity, and layout comparison for a change event."""
        _validate_safe_id(event_id, "event_id")
        event = runtime.storage.get_change_event(event_id)
        if event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Change event '{event_id}' not found.",
            )
        prev_snap = runtime.storage.get_page_snapshot_by_id(event.previous_snapshot_id)
        curr_snap = runtime.storage.get_page_snapshot_by_id(event.current_snapshot_id)
        if prev_snap is None or curr_snap is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="One or both snapshots referenced by this change event no longer exist.",
            )
        return EventComparisonResponse(
            event=event,
            **_build_snapshot_comparison_dict(prev_snap, curr_snap),
        )

    return site_router


router = create_monitor_router()
site_router = create_site_router()
