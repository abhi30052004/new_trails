"""FastAPI application entrypoint and REST API endpoints."""

from __future__ import annotations

import asyncio
from io import BytesIO
import logging
import os
import re
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from PIL import Image
import psycopg
from psycopg_pool import PoolTimeout
from starlette.types import ASGIApp

from .browser import (
    get_active_browser_sessions,
    get_playwright_runtime_status,
    get_process_memory_mb,
    verify_playwright_runtime,
)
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
    get_cors_settings,
    cors_headers_for_origin,
    get_settings,
    sanitize_domain,
    validate_http_url,
)
from .object_storage import (
    NeonObjectStorage,
    close_all_pools,
    describe_database_target,
    normalize_object_key,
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

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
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
monitor_scheduler = MonitorScheduler(
    monitor_service,
    poll_interval_seconds=max(1.0, float(os.getenv("MONITOR_POLL_INTERVAL_SECONDS", "10.0"))),
)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Initialize Neon PostgreSQL stores and manage the capture/monitoring runtimes."""
    settings = get_settings()

    def _init_stores() -> Any:
        init_db(settings.database_url)
        monitor_storage.init_db()
        return monitor_storage.recover_stale_running_jobs()

    try:
        recovery = await asyncio.to_thread(_init_stores)
        logger.info(
            "Neon PostgreSQL initialized (%s); stale_recovery=%s",
            describe_database_target(settings.database_url),
            recovery,
        )
    except Exception:
        logger.exception("Failed to initialize Neon PostgreSQL during startup; health endpoint will report degraded.")
    application.state.playwright_runtime = await verify_playwright_runtime()
    application.state.capture_semaphore = asyncio.Semaphore(settings.max_concurrent_captures)
    application.state.capture_semaphore_loop = asyncio.get_running_loop()
    monitor_scheduler.start()
    logger.info(
        "FastAPI application startup complete (max_concurrent_captures=%d, max_concurrent_checks=%d, active_browsers=%d, rss_mb=%s)",
        settings.max_concurrent_captures,
        monitor_settings.max_concurrent_checks,
        get_active_browser_sessions(),
        get_process_memory_mb(),
    )
    try:
        yield
    finally:
        logger.info(
            "FastAPI shutdown initiated (active_tasks=%d, active_browsers=%d, rss_mb=%s)",
            len(monitor_service._active_tasks),
            get_active_browser_sessions(),
            get_process_memory_mb(),
        )
        monitor_service.begin_shutdown()
        await monitor_scheduler.stop()
        await monitor_service.shutdown()
        application.state.capture_semaphore = None
        application.state.capture_semaphore_loop = None
        close_all_pools()
        logger.info(
            "FastAPI shutdown complete (active_browsers=%d, rss_mb=%s)",
            get_active_browser_sessions(),
            get_process_memory_mb(),
        )


cors_origins, cors_origin_regex = get_cors_settings()


class _CORSWrappedFastAPI(FastAPI):
    """Wrap the entire ASGI stack (including ServerErrorMiddleware) in a single CORSMiddleware."""

    def build_middleware_stack(self) -> ASGIApp:
        return CORSMiddleware(
            super().build_middleware_stack(),
            allow_origins=cors_origins,
            allow_origin_regex=cors_origin_regex,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )


app = _CORSWrappedFastAPI(
    title="Universal Website Screenshot Capture",
    version="0.3.0",
    lifespan=lifespan,
)


def _cors_headers(request: Request) -> dict[str, str]:
    return cors_headers_for_origin(
        request.headers.get("origin"),
        cors_origins,
        cors_origin_regex,
    )


@app.exception_handler(PoolTimeout)
async def _handle_pool_timeout(request: Request, exc: PoolTimeout) -> JSONResponse:
    logger.warning("Neon connection pool exhausted on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database connection pool is busy; please retry shortly."},
        headers=_cors_headers(request),
    )


@app.exception_handler(psycopg.OperationalError)
@app.exception_handler(psycopg.InterfaceError)
async def _handle_db_operational_error(request: Request, exc: Exception) -> JSONResponse:
    sqlstate = getattr(exc, "sqlstate", None)
    logger.exception(
        "Neon PostgreSQL connection error on %s %s (sqlstate=%s): %s",
        request.method,
        request.url.path,
        sqlstate,
        exc,
    )
    return JSONResponse(
        status_code=503,
        content={"detail": "Database connection temporarily unavailable; please retry."},
        headers=_cors_headers(request),
    )


@app.exception_handler(psycopg.Error)
async def _handle_db_error(request: Request, exc: psycopg.Error) -> JSONResponse:
    sqlstate = getattr(exc, "sqlstate", None)
    logger.exception(
        "Neon PostgreSQL query error on %s %s (%s, sqlstate=%s): %s",
        request.method,
        request.url.path,
        type(exc).__name__,
        sqlstate,
        exc,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": f"Database error ({type(exc).__name__})."},
        headers=_cors_headers(request),
    )


@app.exception_handler(HTTPException)
async def _handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    headers = {**(exc.headers or {}), **_cors_headers(request)}
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=headers,
    )


@app.exception_handler(Exception)
async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal server error ({type(exc).__name__})."},
        headers=_cors_headers(request),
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


@app.get("/", tags=["health"])
async def root_status() -> dict[str, str]:
    """Basic root endpoint confirming the backend service is running."""
    return {"status": "ok", "service": "website-change-monitor-api"}


@app.get("/health", tags=["health"])
async def liveness_health() -> dict[str, str]:
    """Lightweight process liveness probe (no database or browser operations)."""
    return {"status": "ok", "service": "website-monitor"}


@app.get("/healthz", response_model=HealthResponse, tags=["health"])
async def healthz(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> HealthResponse | JSONResponse:
    """Platform health check alias returning database and storage readiness."""
    return await health_check(request=request, settings=settings)


@app.get("/api/monitor/health", tags=["change-monitor"])
async def monitor_health() -> dict[str, object]:
    """Verify the monitoring Neon PostgreSQL store and report scheduler status."""
    db_ok = await asyncio.to_thread(monitor_storage.check_health)
    return {
        "status": "ok" if db_ok else "degraded",
        "database_connected": db_ok,
        "database_path": describe_database_target(monitor_settings.database_url),
        "scheduler": get_monitor_scheduler_status(monitor_scheduler),
    }


@app.get("/api/monitor/versions/{version_id}/screenshot", tags=["change-monitor"])
async def serve_monitor_version_screenshot(
    version_id: str,
    download: bool = Query(default=False),
) -> Response:
    """Safely serve a screenshot belonging to a stored monitoring version from Neon object storage."""
    _validate_safe_id(version_id, "version_id")
    version, _ = await asyncio.to_thread(_get_version_by_id, monitor_storage, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail=f"Monitor version '{version_id}' not found.")

    try:
        key = normalize_object_key(version.screenshot_path)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Monitoring screenshot not found.") from exc

    key_name = PurePosixPath(key).name
    if not key.startswith("targets/") or key_name != "screenshot.png":
        raise HTTPException(status_code=404, detail="Monitoring screenshot not found.")

    png_bytes = await asyncio.to_thread(monitor_storage.load_artifact_bytes, key)
    if not png_bytes:
        raise HTTPException(status_code=404, detail="Monitoring screenshot not found.")

    headers = (
        {"Content-Disposition": f'attachment; filename="v{version.version_number}_{version_id}.png"'}
        if download
        else None
    )
    return Response(content=png_bytes, media_type="image/png", headers=headers)


def _collect_execution_screenshots(
    record: ExecutionRecord,
    settings: Settings,
) -> list[tuple[ScreenshotItem, bytes]]:
    """Collect verified screenshot items and their Neon object bytes for an execution."""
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

    object_store = NeonObjectStorage(settings.database_url)
    items: list[tuple[ScreenshotItem, bytes]] = []
    for kind, stored_path in candidates:
        obj_bytes = object_store.get_bytes(stored_path)
        if not obj_bytes:
            continue
        filename = PurePosixPath(stored_path.replace("\\", "/")).name
        if not _SAFE_FILENAME_RE.match(filename):
            continue
        width: int | None = None
        height: int | None = None
        try:
            with Image.open(BytesIO(obj_bytes)) as im:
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
                    size_bytes=len(obj_bytes),
                ),
                obj_bytes,
            )
        )
    return items


@app.get("/api/health", response_model=HealthResponse)
async def health_check(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> HealthResponse | JSONResponse:
    """Return service health and verify live Neon PostgreSQL connectivity."""
    def _check_sync() -> bool:
        init_db(settings.database_url)
        return check_db_health(settings.database_url)

    db_ok = False
    try:
        db_ok = await asyncio.to_thread(_check_sync)
    except Exception:
        logger.exception("Health check failed while verifying Neon PostgreSQL database.")

    pw_status = getattr(request.app.state, "playwright_runtime", None) or get_playwright_runtime_status()
    browser_available = bool(pw_status.get("available")) if isinstance(pw_status, dict) else False

    payload = HealthResponse(
        status="ok" if db_ok else "degraded",
        database_connected=db_ok,
        database_path=describe_database_target(settings.database_url),
        storage_dir="neon-object-storage",
        browser_available=browser_available,
        playwright=pw_status if isinstance(pw_status, dict) else None,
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
                await asyncio.to_thread(
                    validate_http_url, raw_url, allow_private=settings.allow_private_urls
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    await asyncio.to_thread(init_db, settings.database_url)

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
    def _fetch() -> list[ExecutionRecord]:
        init_db(settings.database_url)
        return list_executions(settings.database_url, limit=limit, offset=offset)

    return await asyncio.to_thread(_fetch)


@app.get("/api/executions/{execution_id}", response_model=ExecutionRecord)
async def get_execution_endpoint(
    execution_id: str,
    settings: Settings = Depends(get_settings),
) -> ExecutionRecord:
    """Retrieve a single capture execution record by ID."""
    def _fetch() -> ExecutionRecord | None:
        init_db(settings.database_url)
        return get_execution(settings.database_url, execution_id)

    record = await asyncio.to_thread(_fetch)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")
    return record


@app.get("/api/executions/{execution_id}/screenshots", response_model=ExecutionScreenshotsResponse)
async def get_execution_screenshots_endpoint(
    execution_id: str,
    settings: Settings = Depends(get_settings),
) -> ExecutionScreenshotsResponse:
    """List available screenshots and safe serving/download URLs for an execution."""
    def _fetch() -> tuple[ExecutionRecord | None, list[tuple[ScreenshotItem, bytes]]]:
        init_db(settings.database_url)
        rec = get_execution(settings.database_url, execution_id)
        if rec is None:
            return None, []
        return rec, _collect_execution_screenshots(rec, settings)

    record, collected = await asyncio.to_thread(_fetch)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")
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
) -> Response:
    """Securely serve or download a specific screenshot belonging to an execution."""
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid screenshot filename.")

    def _fetch() -> tuple[ExecutionRecord | None, list[tuple[ScreenshotItem, bytes]]]:
        init_db(settings.database_url)
        rec = get_execution(settings.database_url, execution_id)
        if rec is None:
            return None, []
        return rec, _collect_execution_screenshots(rec, settings)

    record, collected = await asyncio.to_thread(_fetch)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")

    for item, png_bytes in collected:
        if item.filename == filename:
            headers = (
                {"Content-Disposition": f'attachment; filename="{execution_id}_{filename}"'}
                if download
                else None
            )
            return Response(content=png_bytes, media_type="image/png", headers=headers)

    raise HTTPException(status_code=404, detail=f"Screenshot '{filename}' not found for execution.")


@app.get("/api/websites", response_model=WebsitesResponse)
async def get_websites_endpoint(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    settings: Settings = Depends(get_settings),
) -> WebsitesResponse:
    """Group capture history by sanitized website domain using PostgreSQL aggregation."""
    def _fetch() -> tuple[list[dict[str, object]], list[ExecutionRecord]]:
        init_db(settings.database_url)
        return (
            get_website_aggregates(settings.database_url),
            list_all_executions(settings.database_url, limit=limit, offset=offset),
        )

    aggregates, all_records = await asyncio.to_thread(_fetch)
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
    """Delete a single completed/failed execution record and its Neon stored objects."""
    if not _SAFE_EXECUTION_ID_RE.match(execution_id):
        raise HTTPException(status_code=400, detail="Invalid execution ID.")

    def _delete_sync() -> tuple[ExecutionRecord | None, bool]:
        init_db(settings.database_url)
        rec = get_execution(settings.database_url, execution_id)
        if rec is None:
            return None, False
        if rec.status in ("pending", "running"):
            return rec, False
        return rec, delete_execution(settings.database_url, execution_id)

    record, deleted = await asyncio.to_thread(_delete_sync)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Execution '{execution_id}' not found.")

    if record.status in ("pending", "running"):
        raise HTTPException(status_code=409, detail="Cannot delete an active running capture.")

    if not deleted:
        raise HTTPException(status_code=409, detail="Execution became active or was already deleted.")

    return {"status": "deleted", "execution_id": execution_id}


@app.delete("/api/executions")
async def clear_executions_endpoint(
    settings: Settings = Depends(get_settings),
) -> dict[str, int | str]:
    """Clear all non-active execution records and their Neon objects, preserving running captures."""
    def _clear_sync() -> tuple[int, list[Any]]:
        init_db(settings.database_url)
        return clear_executions(settings.database_url)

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


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        workers=1,
    )
