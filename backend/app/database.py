"""Neon PostgreSQL persistence for screenshot capture execution metadata."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config import ExecutionRecord, JourneyStepResult, sanitize_domain
from .object_storage import (
    NeonObjectStorage,
    check_postgres_health,
    get_connection,
    resolve_database_url,
    run_in_transaction,
    run_with_db_retry,
)

CREATE_EXECUTIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS executions (
    execution_id TEXT PRIMARY KEY,
    domain TEXT,
    website_url TEXT NOT NULL,
    page_title TEXT,
    final_url TEXT,
    execution_timestamp TEXT NOT NULL,
    duration_seconds DOUBLE PRECISION,
    execution_type TEXT DEFAULT 'capture',
    journey_name TEXT,
    viewport_dimensions TEXT,
    full_page_dimensions TEXT,
    viewport_screenshot_path TEXT,
    full_page_screenshot_path TEXT,
    scroll_screenshot_paths TEXT,
    page_screenshot_paths TEXT,
    journey_screenshot_paths TEXT,
    journey_steps TEXT,
    selected_options TEXT,
    discovered_options TEXT,
    pricing_summary TEXT,
    pages_captured INTEGER,
    load_more_clicks INTEGER,
    metadata_path TEXT,
    status TEXT NOT NULL,
    error_details TEXT
);

CREATE INDEX IF NOT EXISTS idx_executions_timestamp
    ON executions (execution_timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_executions_domain
    ON executions (domain);
"""

MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("domain", "TEXT"),
    ("duration_seconds", "DOUBLE PRECISION"),
    ("execution_type", "TEXT"),
    ("journey_name", "TEXT"),
    ("viewport_dimensions", "TEXT"),
    ("full_page_dimensions", "TEXT"),
    ("scroll_screenshot_paths", "TEXT"),
    ("page_screenshot_paths", "TEXT"),
    ("journey_screenshot_paths", "TEXT"),
    ("journey_steps", "TEXT"),
    ("selected_options", "TEXT"),
    ("discovered_options", "TEXT"),
    ("pricing_summary", "TEXT"),
    ("pages_captured", "INTEGER"),
    ("load_more_clicks", "INTEGER"),
    ("metadata_path", "TEXT"),
)

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_INITIALIZED: set[str] = set()


def _resolve_db_url(database_ref: str | Path | None = None) -> str:
    if isinstance(database_ref, str) and database_ref.strip():
        return resolve_database_url(database_ref)
    return resolve_database_url(None)


def init_db(database_ref: str | Path | None = None) -> None:
    """Initialize the Neon PostgreSQL executions table, indexes, and object store schema."""
    db_url = _resolve_db_url(database_ref)
    if db_url in _SCHEMA_INITIALIZED:
        return
    with _SCHEMA_LOCK:
        if db_url in _SCHEMA_INITIALIZED:
            return

        def _ensure() -> None:
            with get_connection(db_url) as conn:
                existing_cols = {
                    row["column_name"]
                    for row in conn.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'executions'
                        """
                    ).fetchall()
                }
                if not existing_cols:
                    for stmt in CREATE_EXECUTIONS_TABLE_SQL.strip().split(";"):
                        s = stmt.strip()
                        if s:
                            conn.execute(s)
                else:
                    for col_name, col_type in MIGRATION_COLUMNS:
                        if col_name not in existing_cols:
                            conn.execute(f"ALTER TABLE executions ADD COLUMN IF NOT EXISTS {col_name} {col_type};")
                NeonObjectStorage(db_url).init_schema(conn)

        run_with_db_retry(_ensure)
        _SCHEMA_INITIALIZED.add(db_url)


def check_db_health(database_ref: str | Path | None = None) -> bool:
    """Verify live Neon PostgreSQL connectivity."""
    try:
        db_url = _resolve_db_url(database_ref)
    except RuntimeError:
        return False
    return check_postgres_health(db_url)


def _parse_json_list(raw: Any) -> list[Any] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else None
    except json.JSONDecodeError:
        return None


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _parse_journey_steps(raw: str | None) -> list[JourneyStepResult]:
    items = _parse_json_list(raw) or []
    steps: list[JourneyStepResult] = []
    for item in items:
        if isinstance(item, dict):
            try:
                steps.append(JourneyStepResult.model_validate(item))
            except Exception:
                continue
    return steps


def _row_to_record(row: Mapping[str, Any]) -> ExecutionRecord:
    """Convert a PostgreSQL dict row into an ExecutionRecord model."""
    domain = row.get("domain") or sanitize_domain(str(row["website_url"]))
    raw_type = row.get("execution_type") or "capture"
    exec_type = "journey" if raw_type == "journey" else "capture"
    return ExecutionRecord(
        execution_id=str(row["execution_id"]),
        domain=str(domain),
        website_url=str(row["website_url"]),
        page_title=row.get("page_title"),
        final_url=row.get("final_url"),
        execution_timestamp=str(row["execution_timestamp"]),
        duration_seconds=row.get("duration_seconds"),
        execution_type=exec_type,
        journey_name=row.get("journey_name"),
        viewport_dimensions=_parse_json_list(row.get("viewport_dimensions")),
        full_page_dimensions=_parse_json_list(row.get("full_page_dimensions")),
        viewport_screenshot_path=row.get("viewport_screenshot_path"),
        full_page_screenshot_path=row.get("full_page_screenshot_path"),
        scroll_screenshot_paths=_parse_json_list(row.get("scroll_screenshot_paths")) or [],
        page_screenshot_paths=_parse_json_list(row.get("page_screenshot_paths")) or [],
        journey_screenshot_paths=_parse_json_list(row.get("journey_screenshot_paths")) or [],
        journey_steps=_parse_journey_steps(row.get("journey_steps")),
        selected_options=_parse_json_dict(row.get("selected_options")),
        discovered_options=_parse_json_dict(row.get("discovered_options")),
        pricing_summary=_parse_json_dict(row.get("pricing_summary")),
        pages_captured=int(row["pages_captured"]) if row.get("pages_captured") is not None else 1,
        load_more_clicks=int(row["load_more_clicks"]) if row.get("load_more_clicks") is not None else 0,
        metadata_path=row.get("metadata_path"),
        status=row["status"],
        error_details=row.get("error_details"),
    )


def create_execution(database_ref: str | Path | None, record: ExecutionRecord) -> None:
    """Insert a new execution record into Neon PostgreSQL."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)

    def _op(conn: Any) -> None:
        conn.execute(
            """
            INSERT INTO executions (
                execution_id,
                domain,
                website_url,
                page_title,
                final_url,
                execution_timestamp,
                duration_seconds,
                execution_type,
                journey_name,
                viewport_dimensions,
                full_page_dimensions,
                viewport_screenshot_path,
                full_page_screenshot_path,
                scroll_screenshot_paths,
                page_screenshot_paths,
                journey_screenshot_paths,
                journey_steps,
                selected_options,
                discovered_options,
                pricing_summary,
                pages_captured,
                load_more_clicks,
                metadata_path,
                status,
                error_details
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                record.execution_id,
                record.domain,
                record.website_url,
                record.page_title,
                record.final_url,
                record.execution_timestamp,
                record.duration_seconds,
                record.execution_type,
                record.journey_name,
                json.dumps(record.viewport_dimensions) if record.viewport_dimensions else None,
                json.dumps(record.full_page_dimensions) if record.full_page_dimensions else None,
                record.viewport_screenshot_path,
                record.full_page_screenshot_path,
                json.dumps(record.scroll_screenshot_paths),
                json.dumps(record.page_screenshot_paths),
                json.dumps(record.journey_screenshot_paths),
                json.dumps([step.model_dump() for step in record.journey_steps]),
                json.dumps(record.selected_options),
                json.dumps(record.discovered_options),
                json.dumps(record.pricing_summary),
                record.pages_captured,
                record.load_more_clicks,
                record.metadata_path,
                record.status,
                record.error_details,
            ),
        )

    run_in_transaction(_op, db_url)


def update_execution(database_ref: str | Path | None, record: ExecutionRecord) -> None:
    """Update an existing execution record in Neon PostgreSQL."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)

    def _op(conn: Any) -> None:
        conn.execute(
            """
            UPDATE executions
            SET domain = %s,
                page_title = %s,
                final_url = %s,
                duration_seconds = %s,
                execution_type = %s,
                journey_name = %s,
                viewport_dimensions = %s,
                full_page_dimensions = %s,
                viewport_screenshot_path = %s,
                full_page_screenshot_path = %s,
                scroll_screenshot_paths = %s,
                page_screenshot_paths = %s,
                journey_screenshot_paths = %s,
                journey_steps = %s,
                selected_options = %s,
                discovered_options = %s,
                pricing_summary = %s,
                pages_captured = %s,
                load_more_clicks = %s,
                metadata_path = %s,
                status = %s,
                error_details = %s
            WHERE execution_id = %s
            """,
            (
                record.domain,
                record.page_title,
                record.final_url,
                record.duration_seconds,
                record.execution_type,
                record.journey_name,
                json.dumps(record.viewport_dimensions) if record.viewport_dimensions else None,
                json.dumps(record.full_page_dimensions) if record.full_page_dimensions else None,
                record.viewport_screenshot_path,
                record.full_page_screenshot_path,
                json.dumps(record.scroll_screenshot_paths),
                json.dumps(record.page_screenshot_paths),
                json.dumps(record.journey_screenshot_paths),
                json.dumps([step.model_dump() for step in record.journey_steps]),
                json.dumps(record.selected_options),
                json.dumps(record.discovered_options),
                json.dumps(record.pricing_summary),
                record.pages_captured,
                record.load_more_clicks,
                record.metadata_path,
                record.status,
                record.error_details,
                record.execution_id,
            ),
        )

    run_in_transaction(_op, db_url)


def get_execution(database_ref: str | Path | None, execution_id: str) -> ExecutionRecord | None:
    """Fetch a single execution record by ID."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    def _query() -> dict[str, Any] | None:
        with get_connection(db_url) as conn:
            return conn.execute(
                "SELECT * FROM executions WHERE execution_id = %s",
                (execution_id,),
            ).fetchone()

    row = run_with_db_retry(_query)
    return _row_to_record(row) if row is not None else None


def list_executions(
    database_ref: str | Path | None,
    limit: int = 50,
    offset: int = 0,
) -> list[ExecutionRecord]:
    """List execution records ordered by most recent timestamp first."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    def _query() -> list[dict[str, Any]]:
        with get_connection(db_url) as conn:
            return conn.execute(
                """
                SELECT * FROM executions
                ORDER BY execution_timestamp DESC
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            ).fetchall()

    rows = run_with_db_retry(_query)
    return [_row_to_record(row) for row in rows]


def clear_executions(database_ref: str | Path | None) -> tuple[int, list[ExecutionRecord]]:
    """Delete all non-active execution records and their Neon objects, preserving running captures."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    object_store = NeonObjectStorage(db_url)

    def _op(conn: Any) -> tuple[int, list[ExecutionRecord]]:
        active_rows = conn.execute(
            "SELECT * FROM executions WHERE status IN ('pending', 'running')"
        ).fetchall()
        inactive_rows = conn.execute(
            "SELECT * FROM executions WHERE status NOT IN ('pending', 'running')"
        ).fetchall()
        cur = conn.execute(
            "DELETE FROM executions WHERE status NOT IN ('pending', 'running')"
        )
        keys_to_delete: list[str] = []
        for row in inactive_rows:
            rec = _row_to_record(row)
            for candidate in (
                rec.viewport_screenshot_path,
                rec.full_page_screenshot_path,
                rec.metadata_path,
                *rec.scroll_screenshot_paths,
                *rec.page_screenshot_paths,
                *rec.journey_screenshot_paths,
            ):
                if candidate:
                    keys_to_delete.append(candidate)
            dom = rec.domain or sanitize_domain(rec.website_url)
            object_store.delete_prefix(f"executions/{dom}/{rec.execution_id}", conn=conn)
        if keys_to_delete:
            object_store.delete_keys(keys_to_delete, conn=conn)
        return int(cur.rowcount or 0), [_row_to_record(r) for r in active_rows]

    return run_in_transaction(_op, db_url)


def delete_execution(database_ref: str | Path | None, execution_id: str) -> bool:
    """Delete a single non-active execution record and its Neon objects by ID."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    object_store = NeonObjectStorage(db_url)

    def _op(conn: Any) -> bool:
        row = conn.execute(
            "SELECT * FROM executions WHERE execution_id = %s",
            (execution_id,),
        ).fetchone()
        if row is None:
            return False
        cur = conn.execute(
            "DELETE FROM executions WHERE execution_id = %s AND status NOT IN ('pending', 'running')",
            (execution_id,),
        )
        if int(cur.rowcount or 0) == 0:
            return False
        rec = _row_to_record(row)
        dom = rec.domain or sanitize_domain(rec.website_url)
        object_store.delete_prefix(f"executions/{dom}/{rec.execution_id}", conn=conn)
        object_store.delete_keys(
            [
                k
                for k in (
                    rec.viewport_screenshot_path,
                    rec.full_page_screenshot_path,
                    rec.metadata_path,
                    *rec.scroll_screenshot_paths,
                    *rec.page_screenshot_paths,
                    *rec.journey_screenshot_paths,
                )
                if k
            ],
            conn=conn,
        )
        return True

    return run_in_transaction(_op, db_url)


def get_website_aggregates(database_ref: str | Path | None) -> list[dict[str, object]]:
    """Return PostgreSQL-aggregated capture counts per website_url/domain without row limits."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    def _query() -> list[dict[str, Any]]:
        with get_connection(db_url) as conn:
            return conn.execute(
                """
                SELECT
                    MAX(domain) AS domain,
                    MAX(website_url) AS website_url,
                    COUNT(*) AS total_captures,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_captures,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_captures,
                    MAX(execution_timestamp) AS latest_timestamp
                FROM executions
                GROUP BY COALESCE(domain, website_url)
                ORDER BY latest_timestamp DESC
                """
            ).fetchall()

    rows = run_with_db_retry(_query)
    return [dict(r) for r in rows]


def list_all_executions(
    database_ref: str | Path | None,
    *,
    limit: int = 200,
    offset: int = 0,
) -> list[ExecutionRecord]:
    """Return execution records ordered by most recent timestamp first with a safe bound."""
    db_url = _resolve_db_url(database_ref)
    init_db(db_url)
    def _query() -> list[dict[str, Any]]:
        with get_connection(db_url) as conn:
            return conn.execute(
                "SELECT * FROM executions ORDER BY execution_timestamp DESC LIMIT %s OFFSET %s",
                (limit, offset),
            ).fetchall()

    rows = run_with_db_retry(_query)
    return [_row_to_record(row) for row in rows]
