"""Standalone FastAPI server for the isolated Website Change Monitoring System."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import asyncio
import logging
import os
from pathlib import PurePosixPath

import psycopg
from psycopg_pool import PoolTimeout
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.config import cors_headers_for_origin, get_cors_settings
from app.object_storage import (
    close_all_pools,
    describe_database_target,
    normalize_object_key,
)

from .api import (
    _default_runtime,
    _get_version_by_id,
    _validate_safe_id,
    create_monitor_router,
    create_site_router,
    router as default_monitor_router,
    site_router as default_site_router,
)
from .monitor import ChangeMonitorService, MonitorScheduler
from .storage import MonitorSettings, MonitorStorage

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8001
ALLOWED_CORS_ORIGINS: list[str] = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
]


def _resolve_safe_version_screenshot(
    storage: MonitorStorage,
    version_id: str,
) -> tuple[bytes, int]:
    """Resolve and strictly confine a stored version screenshot PNG inside targets/ in Neon object storage."""
    _validate_safe_id(version_id, "version_id")
    version, _ = _get_version_by_id(storage, version_id)
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Monitor version '{version_id}' not found.",
        )

    try:
        key = normalize_object_key(version.screenshot_path)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Screenshot for version '{version_id}' not found.",
        ) from exc

    key_name = PurePosixPath(key).name
    if not key.startswith("targets/") or key_name != "screenshot.png":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Screenshot for version '{version_id}' not found.",
        )

    png_bytes = storage.load_artifact_bytes(key)
    if not png_bytes:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Screenshot for version '{version_id}' not found.",
        )
    return png_bytes, version.version_number


def create_monitor_app(
    *,
    service: ChangeMonitorService | None = None,
    scheduler: MonitorScheduler | None = None,
    settings: MonitorSettings | None = None,
) -> FastAPI:
    """Create the standalone FastAPI application for website change monitoring."""
    resolved_settings = settings or (service.settings if service else MonitorSettings())
    resolved_storage = service.storage if service else MonitorStorage(resolved_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            await asyncio.to_thread(resolved_storage.init_db)
        except Exception:
            logging.getLogger(__name__).exception("Failed to initialize Neon PostgreSQL in standalone server.")
        try:
            yield
        finally:
            active_scheduler = scheduler or _default_runtime.scheduler
            active_service = service or _default_runtime.service
            active_service.begin_shutdown()
            await active_scheduler.stop()
            await active_service.shutdown()
            close_all_pools()

    monitor_app = FastAPI(
        title="Website Change Detection & Monitoring API",
        version="0.1.0",
        lifespan=lifespan,
    )

    cors_origins, cors_origin_regex = get_cors_settings()

    def _cors_headers(request: Request) -> dict[str, str]:
        return cors_headers_for_origin(
            request.headers.get("origin"),
            cors_origins,
            cors_origin_regex,
        )

    @monitor_app.exception_handler(PoolTimeout)
    async def _handle_pool_timeout(request: Request, exc: PoolTimeout) -> JSONResponse:
        logging.getLogger(__name__).warning("Neon pool exhausted on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(
            status_code=503,
            content={"detail": "Database connection pool is busy; please retry shortly."},
            headers=_cors_headers(request),
        )

    @monitor_app.exception_handler(psycopg.OperationalError)
    @monitor_app.exception_handler(psycopg.InterfaceError)
    async def _handle_db_operational_error(request: Request, exc: Exception) -> JSONResponse:
        logging.getLogger(__name__).exception(
            "Neon PostgreSQL connection error on %s %s: %s", request.method, request.url.path, exc
        )
        return JSONResponse(
            status_code=503,
            content={"detail": "Database connection temporarily unavailable; please retry."},
            headers=_cors_headers(request),
        )

    @monitor_app.exception_handler(psycopg.Error)
    async def _handle_db_error(request: Request, exc: psycopg.Error) -> JSONResponse:
        logging.getLogger(__name__).exception(
            "Neon PostgreSQL query error on %s %s (%s): %s",
            request.method,
            request.url.path,
            type(exc).__name__,
            exc,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": f"Database error ({type(exc).__name__})."},
            headers=_cors_headers(request),
        )

    @monitor_app.exception_handler(HTTPException)
    async def _handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        headers = {**(exc.headers or {}), **_cors_headers(request)}
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=headers,
        )

    @monitor_app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logging.getLogger(__name__).exception(
            "Unhandled error on %s %s: %s", request.method, request.url.path, exc
        )
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal server error ({type(exc).__name__})."},
            headers=_cors_headers(request),
        )

    monitor_app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=cors_origin_regex,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    if service is None and scheduler is None and settings is None:
        monitor_app.include_router(default_monitor_router)
        monitor_app.include_router(default_site_router)
    else:
        monitor_app.include_router(
            create_monitor_router(
                service=service,
                scheduler=scheduler,
                settings=resolved_settings,
            )
        )
        monitor_app.include_router(
            create_site_router(
                service=service,
                scheduler=scheduler,
                settings=resolved_settings,
            )
        )

    @monitor_app.get("/api/monitor/health", tags=["change-monitor"])
    async def monitor_health() -> dict[str, object]:
        """Verify standalone monitor Neon PostgreSQL connectivity."""
        db_ok = await asyncio.to_thread(resolved_storage.check_health)
        return {
            "status": "ok" if db_ok else "degraded",
            "database_connected": db_ok,
            "database_path": describe_database_target(resolved_storage.settings.database_url),
            "storage_dir": "neon-object-storage",
        }

    @monitor_app.get(
        "/api/monitor/versions/{version_id}/screenshot",
        tags=["change-monitor"],
    )
    async def serve_monitor_version_screenshot(
        version_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        """Safely serve a stored PNG screenshot belonging to a monitoring version."""
        png_bytes, version_number = await asyncio.to_thread(
            _resolve_safe_version_screenshot,
            resolved_storage,
            version_id,
        )
        headers = (
            {
                "Content-Disposition": (
                    f'attachment; filename="v{version_number}_{version_id}.png"'
                )
            }
            if download
            else None
        )
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers=headers,
        )

    return monitor_app


app = create_monitor_app()


if __name__ == "__main__":
    uvicorn.run(
        "app.change_monitor.server:app",
        host=os.getenv("MONITOR_HOST", os.getenv("HOST", DEFAULT_HOST)),
        port=int(os.getenv("MONITOR_PORT", os.getenv("PORT", str(DEFAULT_PORT)))),
        reload=False,
    )
