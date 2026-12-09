"""Neon PostgreSQL connection pooling and binary/object storage layer."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger(__name__)

T = TypeVar("T")

STORED_OBJECTS_DDL = """
CREATE TABLE IF NOT EXISTS stored_objects (
    object_key TEXT PRIMARY KEY,
    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes BIGINT NOT NULL DEFAULT 0,
    data BYTEA NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stored_objects_key_prefix
    ON stored_objects (object_key text_pattern_ops);
"""

_POOL_LOCK = threading.Lock()
_POOLS: dict[str, ConnectionPool] = {}
_OBJECT_SCHEMA_LOCK = threading.Lock()
_OBJECT_SCHEMA_INITIALIZED: set[str] = set()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_object_key(raw_key: str) -> str:
    """Normalize and validate an object storage key, preventing path traversal."""
    cleaned = raw_key.replace("\\", "/").strip().lstrip("/")
    if not cleaned:
        raise ValueError("Object key cannot be empty.")
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError(f"Invalid object key '{raw_key}'.")
    return "/".join(parts)


def resolve_database_url(explicit_url: str | None = None) -> str:
    """Resolve and normalize the Neon PostgreSQL connection string from args or environment."""
    raw = (
        explicit_url
        or os.getenv("DATABASE_URL", "").strip()
        or os.getenv("NEON_DATABASE_URL", "").strip()
    )
    if not raw:
        raise RuntimeError(
            "DATABASE_URL (Neon PostgreSQL connection string) is not configured."
        )
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]

    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if "neon.tech" in host:
        query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
        if "sslmode" not in query_items:
            query_items["sslmode"] = "require"
            raw = urlunparse(parsed._replace(query=urlencode(query_items)))
    return raw


def describe_database_target(database_url: str | None = None) -> str:
    """Return a non-secret display label (host/db) for health responses and logs."""
    try:
        resolved = resolve_database_url(database_url)
    except RuntimeError:
        return "neon-postgresql (unconfigured)"
    parsed = urlparse(resolved)
    host = parsed.hostname or "neon-postgresql"
    db_name = (parsed.path or "").lstrip("/") or "neondb"
    return f"{host}/{db_name}"


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _check_neon_connection(conn: psycopg.Connection[dict[str, Any]]) -> None:
    """Validate that a pooled Neon PostgreSQL connection responds to a real SELECT 1 query."""
    if conn.closed or conn.broken:
        raise psycopg.OperationalError("Pooled connection is already closed.")
    prev_autocommit = conn.autocommit
    if not prev_autocommit:
        conn.autocommit = True
    try:
        conn.execute("SELECT 1")
    finally:
        if not prev_autocommit:
            try:
                conn.autocommit = False
            except Exception:
                pass


def run_with_db_retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    retry_delay_seconds: float = 0.15,
) -> T:
    """Retry a self-contained DB operation when Neon closes an idle/stale connection."""
    total_attempts = max(1, attempts)
    for attempt in range(total_attempts):
        try:
            return fn()
        except PoolTimeout as exc:
            logger.warning("Neon PostgreSQL connection pool timeout: %s", exc)
            raise
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            sqlstate = getattr(exc, "sqlstate", None)
            if attempt + 1 >= total_attempts:
                logger.error(
                    "Neon PostgreSQL operation failed after %d attempt(s) (%s, sqlstate=%s): %s",
                    total_attempts,
                    type(exc).__name__,
                    sqlstate,
                    exc,
                )
                raise
            logger.warning(
                "Transient Neon PostgreSQL connection error (attempt %d/%d, %s, sqlstate=%s): %s; retrying",
                attempt + 1,
                total_attempts,
                type(exc).__name__,
                sqlstate,
                exc,
            )
            if retry_delay_seconds > 0:
                time.sleep(retry_delay_seconds * (attempt + 1))
    raise AssertionError("Unreachable")


def run_in_transaction(
    fn: Callable[[psycopg.Connection[dict[str, Any]]], T],
    database_url: str | None = None,
    *,
    attempts: int = 3,
) -> T:
    """Execute a transactional callback against a pooled Neon connection with retry."""
    def _op() -> T:
        with get_connection(database_url) as conn:
            return fn(conn)

    return run_with_db_retry(_op, attempts=attempts)


def _float_env(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def get_pool(database_url: str | None = None) -> ConnectionPool:
    """Return a process-wide psycopg ConnectionPool tuned for Neon serverless PostgreSQL."""
    resolved = resolve_database_url(database_url)
    with _POOL_LOCK:
        pool = _POOLS.get(resolved)
        if pool is None or pool.closed:
            min_size = _int_env("NEON_POOL_MIN_SIZE", 0, minimum=0, maximum=10)
            max_size = _int_env("NEON_POOL_MAX_SIZE", 10, minimum=max(1, min_size), maximum=50)
            timeout = float(_int_env("NEON_CONNECT_TIMEOUT", 15, minimum=3, maximum=120))
            max_idle = _float_env("NEON_POOL_MAX_IDLE", 60.0, minimum=5.0, maximum=600.0)
            max_lifetime = _float_env("NEON_POOL_MAX_LIFETIME", 300.0, minimum=30.0, maximum=3600.0)
            pool = ConnectionPool(
                conninfo=resolved,
                min_size=min_size,
                max_size=max_size,
                max_idle=max_idle,
                max_lifetime=max_lifetime,
                timeout=timeout,
                check=_check_neon_connection,
                kwargs={
                    "row_factory": dict_row,
                    "connect_timeout": int(timeout),
                    "prepare_threshold": None,
                    "keepalives": 1,
                    "keepalives_idle": 15,
                    "keepalives_interval": 5,
                    "keepalives_count": 3,
                },
                open=True,
            )
            _POOLS[resolved] = pool
        return pool


@contextmanager
def get_connection(database_url: str | None = None) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """Borrow a pooled Neon PostgreSQL connection inside a commit/rollback context."""
    pool = get_pool(database_url)
    try:
        with pool.connection() as conn:
            yield conn
    except PoolTimeout:
        try:
            logger.warning("Neon pool exhausted for %s; stats=%s", describe_database_target(database_url), pool.get_stats())
        except Exception:
            pass
        raise


def close_all_pools() -> None:
    """Close all open Neon connection pools cleanly on application shutdown."""
    with _POOL_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        try:
            pool.close()
        except Exception:
            pass
    with _OBJECT_SCHEMA_LOCK:
        _OBJECT_SCHEMA_INITIALIZED.clear()


def check_postgres_health(database_url: str | None = None) -> bool:
    """Execute SELECT 1 against Neon PostgreSQL to confirm live connectivity."""
    try:
        def _ping() -> dict[str, Any] | None:
            with get_connection(database_url) as conn:
                return conn.execute("SELECT 1 AS ok").fetchone()

        row = run_with_db_retry(_ping, attempts=2)
        return row is not None and int(row["ok"]) == 1
    except Exception as exc:
        logger.warning(
            "Neon PostgreSQL health check failed for %s (%s): %s",
            describe_database_target(database_url),
            type(exc).__name__,
            exc,
        )
        return False


@dataclass(frozen=True)
class StoredObject:
    """Binary object payload and metadata stored in Neon PostgreSQL."""

    object_key: str
    content_type: str
    size_bytes: int
    data: bytes
    created_at: str
    updated_at: str


class NeonObjectStorage:
    """PostgreSQL BYTEA object store replacing local filesystem artifacts."""

    def __init__(self, database_url: str | None = None) -> None:
        self._explicit_database_url = database_url

    @property
    def database_url(self) -> str:
        return resolve_database_url(self._explicit_database_url)

    def init_schema(self, conn: psycopg.Connection[dict[str, Any]] | None = None) -> None:
        """Create the stored_objects table and prefix index if missing."""
        db_url = self.database_url
        if db_url in _OBJECT_SCHEMA_INITIALIZED:
            return
        with _OBJECT_SCHEMA_LOCK:
            if db_url in _OBJECT_SCHEMA_INITIALIZED:
                return

            def _ensure(c: psycopg.Connection[dict[str, Any]]) -> None:
                exists_row = c.execute(
                    """
                    SELECT 1 AS present
                    FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'stored_objects'
                    """
                ).fetchone()
                if exists_row is not None:
                    return
                for stmt in STORED_OBJECTS_DDL.strip().split(";"):
                    s = stmt.strip()
                    if s:
                        c.execute(s)

            if conn is not None:
                _ensure(conn)
            else:
                def _run() -> None:
                    with get_connection(db_url) as pooled_conn:
                        _ensure(pooled_conn)

                run_with_db_retry(_run)
            _OBJECT_SCHEMA_INITIALIZED.add(db_url)

    def put_bytes(
        self,
        object_key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> str:
        """Store or overwrite binary bytes at object_key and return the normalized key."""
        key = normalize_object_key(object_key)
        self.init_schema(conn)
        now = _utc_now_iso()
        payload = bytes(data)

        def _exec(c: psycopg.Connection[dict[str, Any]]) -> None:
            c.execute(
                """
                INSERT INTO stored_objects (
                    object_key, content_type, size_bytes, data, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (object_key) DO UPDATE SET
                    content_type = EXCLUDED.content_type,
                    size_bytes = EXCLUDED.size_bytes,
                    data = EXCLUDED.data,
                    updated_at = EXCLUDED.updated_at
                """,
                (key, content_type, len(payload), payload, now, now),
            )

        if conn is not None:
            _exec(conn)
        else:
            run_in_transaction(_exec, self.database_url)
        return key

    def put_text(
        self,
        object_key: str,
        text: str,
        *,
        content_type: str = "text/plain; charset=utf-8",
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> str:
        """Store UTF-8 text in Neon object storage."""
        return self.put_bytes(
            object_key,
            text.encode("utf-8"),
            content_type=content_type,
            conn=conn,
        )

    def put_json(
        self,
        object_key: str,
        payload: Any,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> str:
        """Serialize JSON and store it in Neon object storage."""
        return self.put_text(
            object_key,
            json.dumps(payload, indent=2, ensure_ascii=False),
            content_type="application/json; charset=utf-8",
            conn=conn,
        )

    def get_bytes(
        self,
        object_key: str,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> bytes | None:
        """Retrieve raw bytes for object_key, or None if not found."""
        try:
            key = normalize_object_key(object_key)
        except ValueError:
            return None
        self.init_schema(conn)

        def _fetch(c: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            return c.execute(
                "SELECT data FROM stored_objects WHERE object_key = %s",
                (key,),
            ).fetchone()

        if conn is not None:
            row = _fetch(conn)
        else:
            row = run_in_transaction(_fetch, self.database_url)
        if row is None or row["data"] is None:
            return None
        return bytes(row["data"])

    def get_object(
        self,
        object_key: str,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> StoredObject | None:
        """Retrieve full object record including content_type, size_bytes, and bytes."""
        try:
            key = normalize_object_key(object_key)
        except ValueError:
            return None
        self.init_schema(conn)

        def _fetch(c: psycopg.Connection[dict[str, Any]]) -> dict[str, Any] | None:
            return c.execute(
                """
                SELECT object_key, content_type, size_bytes, data, created_at, updated_at
                FROM stored_objects
                WHERE object_key = %s
                """,
                (key,),
            ).fetchone()

        if conn is not None:
            row = _fetch(conn)
        else:
            row = run_in_transaction(_fetch, self.database_url)
        if row is None:
            return None
        return StoredObject(
            object_key=str(row["object_key"]),
            content_type=str(row["content_type"]),
            size_bytes=int(row["size_bytes"]),
            data=bytes(row["data"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def exists(self, object_key: str) -> bool:
        """Return True if object_key exists in stored_objects."""
        try:
            key = normalize_object_key(object_key)
        except ValueError:
            return False
        self.init_schema()
        row = run_in_transaction(
            lambda conn: conn.execute(
                "SELECT 1 AS present FROM stored_objects WHERE object_key = %s",
                (key,),
            ).fetchone(),
            self.database_url,
        )
        return row is not None

    def delete(
        self,
        object_key: str,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> bool:
        """Delete a single object key from stored_objects."""
        try:
            key = normalize_object_key(object_key)
        except ValueError:
            return False
        self.init_schema(conn)

        def _exec(c: psycopg.Connection[dict[str, Any]]) -> int:
            cur = c.execute("DELETE FROM stored_objects WHERE object_key = %s", (key,))
            return int(cur.rowcount or 0)

        if conn is not None:
            return _exec(conn) > 0
        return run_in_transaction(_exec, self.database_url) > 0

    def delete_keys(
        self,
        keys: Iterable[str],
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> int:
        """Delete an iterable of object keys in a single statement."""
        normalized: list[str] = []
        for raw_key in keys:
            if not raw_key:
                continue
            try:
                normalized.append(normalize_object_key(raw_key))
            except ValueError:
                continue
        if not normalized:
            return 0
        self.init_schema(conn)

        def _exec(c: psycopg.Connection[dict[str, Any]]) -> int:
            cur = c.execute(
                "DELETE FROM stored_objects WHERE object_key = ANY(%s)",
                (normalized,),
            )
            return int(cur.rowcount or 0)

        if conn is not None:
            return _exec(conn)
        return run_in_transaction(_exec, self.database_url)

    def delete_prefix(
        self,
        prefix: str,
        *,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> int:
        """Delete all objects whose object_key starts with the normalized prefix."""
        norm_prefix = normalize_object_key(prefix.rstrip("/")) + "/"
        escaped = norm_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"{escaped}%"
        self.init_schema(conn)

        def _exec(c: psycopg.Connection[dict[str, Any]]) -> int:
            cur = c.execute(
                "DELETE FROM stored_objects WHERE object_key LIKE %s ESCAPE '\\'",
                (pattern,),
            )
            return int(cur.rowcount or 0)

        if conn is not None:
            return _exec(conn)
        return run_in_transaction(_exec, self.database_url)

    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored object keys optionally filtered by prefix."""
        self.init_schema()

        def _query(conn: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
            if prefix:
                norm_prefix = normalize_object_key(prefix.rstrip("/")) + "/"
                escaped = norm_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                return conn.execute(
                    "SELECT object_key FROM stored_objects WHERE object_key LIKE %s ESCAPE '\\' ORDER BY object_key ASC",
                    (f"{escaped}%",),
                ).fetchall()
            return conn.execute(
                "SELECT object_key FROM stored_objects ORDER BY object_key ASC"
            ).fetchall()

        rows = run_in_transaction(_query, self.database_url)
        return [str(r["object_key"]) for r in rows]
