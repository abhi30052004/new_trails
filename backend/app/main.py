"""FastAPI application entrypoint and REST API endpoints."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image

from .capture import capture_websites
from .config import (
    CaptureRequest,
    CaptureResponse,
    ExecutionRecord,
    ExecutionScreenshotsResponse,
    HealthResponse,
    ScreenshotItem,
    Settings,
    WebsiteSummary,
    WebsitesResponse,
    get_settings,
    resolve_screenshot_path,
    sanitize_domain,
    validate_http_url,
)
from .change_monitor.api import (
    _get_version_by_id,
    _validate_safe_id,
    create_monitor_router,
    create_site_router,
    get_monitor_scheduler_status,
)
from .change_monitor.monitor import ChangeMonitorService, MonitorScheduler
from .change_monitor.storage import MonitorSettings, MonitorStorage
from .database import (
    check_db_health,
    clear_executions,
    delete_execution,
    get_execution,
    get_website_aggregates,
    init_db,
    list_all_executions,
    list_executions,
)

logger = logging.getLogger(__name__)
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9_.-]+\.png$")
_SAFE_EXECUTION_ID_RE = re.compile(r"^[a-zA-Z0-9-]+$")


def _get_capture_semaphore(request: Request, limit: int) -> asyncio.Semaphore:
    """Return the lifespan-managed capture semaphore bound to the active event loop."""
    current_loop = asyncio.get_running_loop()
    sem: asyncio.Semaphore | None = getattr(request.app.state, "capture_semaphore", None)
    sem_loop = getattr(request.app.state, "capture_semaphore_loop", None)
    if sem is None or sem_loop is not current_loop:
        sem = asyncio.Semaphore(limit)
        request.app.state.capture_semaphore = sem
        request.app.state.capture_semaphore_loop = current_loop
    return sem


# The monitoring runtime is shared by the unified API router and application lifespan.
monitor_settings = MonitorSettings()
monitor_storage = MonitorStorage(monitor_settings)
monitor_service = ChangeMonitorService(storage=monitor_storage, settings=monitor_settings)
monitor_scheduler = MonitorScheduler(monitor_service, poll_interval_seconds=1.0)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Initialize both SQLite stores and manage the capture/monitoring runtimes."""
    settings = get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.database_path)
    monitor_storage.init_db()
    monitor_storage.recover_stale_running_jobs()
    application.state.capture_semaphore = asyncio.Semaphore(settings.max_concurrent_captures)
    application.state.capture_semaphore_loop = asyncio.get_running_loop()
    monitor_scheduler.start()
    try:
        yield
    finally:
        await monitor_scheduler.stop()
        application.state.capture_semaphore = None
        application.state.capture_semaphore_loop = None


app = FastAPI(
    title="Universal Website Screenshot Capture",
    version="0.3.0",
    lifespan=lifespan,
)

# Keep screenshot capture, site discovery, and change monitoring under one FastAPI application.
app.include_router(
    create_monitor_router(
        service=monitor_service,
        scheduler=monitor_scheduler,
        settings=monitor_settings,
    )
)
app.include_router(
    create_site_router(
        service=monitor_service,
        scheduler=monitor_scheduler,
        settings=monitor_settings,
    )
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)


@app.get("/api/monitor/health", tags=["change-monitor"])
async def monitor_health() -> dict[str, object]:
    """Verify the monitoring SQLite store and report scheduler status."""
    monitor_storage.init_db()
    with closing(monitor_storage._connect()) as conn:
        row = conn.execute("SELECT 1").fetchone()
    db_ok = row is not None and row[0] == 1
    return {
        "status": "ok" if db_ok else "degraded",
        "database_connected": db_ok,
        "database_path": monitor_settings.database_path.name,
        "scheduler": get_monitor_scheduler_status(monitor_scheduler),
    }


@app.get("/api/monitor/versions/{version_id}/screenshot", tags=["change-monitor"])
async def serve_monitor_version_screenshot(
    version_id: str,
    download: bool = Query(default=False),
) -> FileResponse:
    """Safely serve a screenshot belonging to a stored monitoring version."""
    _validate_safe_id(version_id, "version_id")
    version, _ = _get_version_by_id(monitor_storage, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail=f"Monitor version '{version_id}' not found.")

    storage_root = monitor_settings.storage_dir.resolve()
    targets_root = (storage_root / "targets").resolve()
    screenshot_path = monitor_storage.resolve_artifact_path(version.screenshot_path).resolve()
    if (
        screenshot_path == targets_root
        or not screenshot_path.is_relative_to(targets_root)
        or screenshot_path.suffix.lower() != ".png"
        or screenshot_path.name != "screenshot.png"
        or not screenshot_path.is_file()
    ):
        raise HTTPException(status_code=404, detail="Monitoring screenshot not found.")

    headers = (
        {"Content-Disposition": f'attachment; filename="v{version.version_number}_{version_id}.png"'}
        if download else None
    )
    return FileResponse(screenshot_path, media_type="image/png", headers=headers)


def _collect_execution_screenshots(
    record: ExecutionRecord,
    settings: Settings,
) -> list[tuple[ScreenshotItem, Path]]:
    """Collect verified screenshot items and their resolved local paths for an execution."""
    candidates: list[tuple[str, str]] = []
    if record.viewport_screenshot_path:
        candidates.append(("viewport", record.viewport_screenshot_path))
    if record.full_page_screenshot_path:
        candidates.append(("full_page", record.full_page_screenshot_path))
    for spath in record.scroll_screenshot_paths:
        candidates.append(("scroll", spath))
    for ppath in record.page_screenshot_paths:
        candidates.append(("page", ppath))
    for jpath in record.journey_screenshot_paths:
        candidates.append(("journey", jpath))

    items: list[tuple[ScreenshotItem, Path]] = []
    for kind, stored_path in candidates:
        resolved = resolve_screenshot_path(stored_path, settings.storage_dir)
        if not resolved.is_file():
            continue
        filename = resolved.name
        if not _SAFE_FILENAME_RE.match(filename):
            continue
        width: int | None = None
        height: int | None = None
        try:
            with Image.open(resolved) as im:
                width, height = im.width, im.height
        except Exception:
            pass
        base_url = f"/api/executions/{record.execution_id}/screenshots/{filename}"
        items.append(
            (
                ScreenshotItem(
                    filename=filename,
                    kind=kind,  # type: ignore[arg-type]
                    relative_path=stored_path,
                    url=base_url,
                    download_url=f"{base_url}?download=true",
                    width=width,
                    height=height,
                    size_bytes=resolved.stat().st_size,
                ),
                resolved,
            )
        )
    return items


@app.get("/api/health", response_model=HealthResponse)
async def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse | JSONResponse:
    """Return service health and verify actual SQLite connectivity."""
    db_ok = False
    try:
        init_db(settings.database_path)
        db_ok = check_db_health(settings.database_path)
    except Exception:
        logger.exception("Health check failed while verifying SQLite database.")

    payload = HealthResponse(
        status="ok" if db_ok else "degraded",
        database_connected=db_ok,
        database_path=settings.database_path.name,
        storage_dir=settings.storage_dir.name,
    )
    if not db_ok:
        return JSONResponse(status_code=503, content=payload.model_dump())
    return payload


@app.post("/api/capture", response_model=CaptureResponse)
async def capture_endpoint(
    request: Request,
    payload: CaptureRequest,
    settings: Settings = Depends(get_settings),
) -> CaptureResponse:
    """Validate URLs against SSRF rules and capture viewport/full-page screenshots."""
    validated_urls: list[str] = []
    for raw_url in payload.resolved_urls:
        try:
            validated_urls.append(
                validate_http_url(raw_url, allow_private=settings.allow_private_urls)
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.database_path)

    semaphore = _get_capture_semaphore(request, settings.max_concurrent_captures)
    async with semaphore:
        executions = await capture_websites(
            urls=validated_urls,
            options=payload.options,
            settings=settings,
        )
    return CaptureResponse(executions=executions)


@app.get("/api/executions", response_model=list[ExecutionRecord])
async def get_executions_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    settings: Settings = Depends(get_settings),
) -> list[ExecutionRecord]:
    """List stored capture execution records."""
    init_db(settings.database_path)
    return list_executions(settings.database_path, limit=limit, offset=offset)


@app.get("/api/executions/{execution_id}", response_model=ExecutionRecord)
async def get_execution_endpoint(
    execution_id: str,
    settings: Settings = Depends(get_settings),
) -> ExecutionRecord:
    """Retrieve a single capture execution record by ID."""
    init_db(settings.database_path)
    record = get_execution(settings.database_path, execution_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")
    return record


@app.get("/api/executions/{execution_id}/screenshots", response_model=ExecutionScreenshotsResponse)
async def get_execution_screenshots_endpoint(
    execution_id: str,
    settings: Settings = Depends(get_settings),
) -> ExecutionScreenshotsResponse:
    """List available screenshots and safe serving/download URLs for an execution."""
    init_db(settings.database_path)
    record = get_execution(settings.database_path, execution_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")
    collected = _collect_execution_screenshots(record, settings)
    return ExecutionScreenshotsResponse(
        execution_id=execution_id,
        domain=record.domain or sanitize_domain(record.website_url),
        screenshots=[item for item, _ in collected],
    )


@app.get("/api/executions/{execution_id}/screenshots/{filename}")
async def serve_execution_screenshot_endpoint(
    execution_id: str,
    filename: str,
    download: bool = Query(default=False),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Securely serve or download a specific screenshot file belonging to an execution."""
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid screenshot filename.")

    init_db(settings.database_path)
    record = get_execution(settings.database_path, execution_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")

    for item, resolved_path in _collect_execution_screenshots(record, settings):
        if item.filename == filename:
            headers = (
                {"Content-Disposition": f'attachment; filename="{execution_id}_{filename}"'}
                if download
                else None
            )
            return FileResponse(path=resolved_path, media_type="image/png", headers=headers)

    raise HTTPException(status_code=404, detail=f"Screenshot '{filename}' not found for execution.")


def _resolve_execution_folder(record: ExecutionRecord, storage_dir: Path) -> Path | None:
    """Safely resolve the execution folder inside storage_dir without allowing path traversal."""
    if not _SAFE_EXECUTION_ID_RE.match(record.execution_id):
        return None
    storage_root = storage_dir.resolve()
    candidates: list[Path] = []
    if record.domain:
        candidates.append(storage_root / sanitize_domain(record.domain) / record.execution_id)
    candidates.append(storage_root / sanitize_domain(record.website_url) / record.execution_id)
    candidates.append(storage_root / "executions" / record.execution_id)
    candidates.append(storage_root / record.execution_id)

    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved != storage_root and resolved.is_relative_to(storage_root) and resolved.is_dir():
            return resolved
    return None


@app.get("/api/websites", response_model=WebsitesResponse)
async def get_websites_endpoint(
    settings: Settings = Depends(get_settings),
) -> WebsitesResponse:
    """Group capture history by sanitized website domain using SQLite aggregation."""
    init_db(settings.database_path)
    aggregates = get_website_aggregates(settings.database_path)
    all_records = list_all_executions(settings.database_path)
    grouped: dict[str, list[ExecutionRecord]] = defaultdict(list)
    for rec in all_records:
        dom = rec.domain or sanitize_domain(rec.website_url)
        grouped[dom].append(rec)

    websites: list[WebsiteSummary] = []
    total_captures = 0
    for agg in aggregates:
        dom = str(agg["domain"] or sanitize_domain(str(agg["website_url"])))
        recs = grouped.get(dom, [])
        count = int(agg["total_captures"] or 0)
        total_captures += count
        websites.append(
            WebsiteSummary(
                domain=dom,
                total_captures=count,
                completed_captures=int(agg["completed_captures"] or 0),
                failed_captures=int(agg["failed_captures"] or 0),
                latest_timestamp=str(agg["latest_timestamp"]),
                latest_status=recs[0].status if recs else "completed",
                executions=recs,
            )
        )

    return WebsitesResponse(
        total_websites=len(websites),
        total_captures=total_captures,
        websites=websites,
    )


@app.delete("/api/executions/{execution_id}")
async def delete_execution_endpoint(
    execution_id: str,
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """Delete a single completed/failed execution record and its storage folder."""
    if not _SAFE_EXECUTION_ID_RE.match(execution_id):
        raise HTTPException(status_code=400, detail="Invalid execution ID.")

    init_db(settings.database_path)
    record = get_execution(settings.database_path, execution_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")

    if record.status in ("pending", "running"):
        raise HTTPException(status_code=409, detail="Cannot delete an active running capture.")

    folder = _resolve_execution_folder(record, settings.storage_dir)
    if folder is not None:
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            logger.exception("Failed to remove storage folder for execution %s", execution_id)
            raise HTTPException(status_code=500, detail="Failed to delete execution storage folder.") from exc
        parent = folder.parent
        storage_root = settings.storage_dir.resolve()
        if parent != storage_root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()

    if not delete_execution(settings.database_path, execution_id):
        raise HTTPException(status_code=409, detail="Execution became active or was already deleted.")

    return {"status": "deleted", "execution_id": execution_id}


@app.delete("/api/executions")
async def clear_executions_endpoint(
    settings: Settings = Depends(get_settings),
) -> dict[str, int | str]:
    """Clear all non-active execution records and their storage folders, preserving running captures."""
    def _clear_sync() -> tuple[int, list[Any]]:
        init_db(settings.database_path)
        deleted_count, active = clear_executions(settings.database_path)
        active_set = {rec.execution_id for rec in active}

        if settings.storage_dir.is_dir():
            db_name = settings.database_path.name
            protected_files = {db_name, f"{db_name}-wal", f"{db_name}-shm"}
            storage_root = settings.storage_dir.resolve()

            for entry in list(storage_root.iterdir()):
                if entry.name in protected_files:
                    continue
                if entry.is_file():
                    entry.unlink(missing_ok=True)
                    continue
                if entry.is_dir():
                    if entry.name in active_set:
                        continue
                    for child in list(entry.iterdir()):
                        if child.is_dir() and child.name not in active_set:
                            shutil.rmtree(child, ignore_errors=True)
                        elif child.is_file():
                            child.unlink(missing_ok=True)
                    if not any(entry.iterdir()):
                        entry.rmdir()
        return deleted_count, active

    deleted, active_records = await asyncio.to_thread(_clear_sync)

    if active_records:
        return {
            "status": "partial",
            "deleted_records": deleted,
            "skipped_active": len(active_records),
            "message": f"Cleared {deleted} completed/failed captures; preserved {len(active_records)} active capture(s).",
        }

    return {
        "status": "cleared",
        "deleted_records": deleted,
        "skipped_active": 0,
        "message": f"Cleared {deleted} capture(s).",
    }
