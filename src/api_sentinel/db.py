"""SQLite persistence layer for API Sentinel."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS endpoints (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL,
        method TEXT NOT NULL DEFAULT 'GET' CHECK (method IN ('GET', 'HEAD')),
        expected_statuses TEXT NOT NULL,
        timeout_seconds INTEGER NOT NULL CHECK (timeout_seconds BETWEEN 1 AND 120),
        failure_threshold INTEGER NOT NULL DEFAULT 2 CHECK (failure_threshold >= 1),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS monitor_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_key TEXT UNIQUE,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        trigger_source TEXT NOT NULL CHECK (trigger_source IN ('schedule', 'workflow_dispatch', 'local')),
        status TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'PARTIAL_ERROR', 'FAILED')),
        endpoints_checked INTEGER NOT NULL DEFAULT 0,
        notes TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES monitor_runs(id) ON DELETE CASCADE,
        endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
        checked_at TEXT NOT NULL,
        status_code INTEGER,
        response_time_ms REAL CHECK (response_time_ms IS NULL OR response_time_ms >= 0),
        is_up INTEGER NOT NULL CHECK (is_up IN (0, 1)),
        error_type TEXT,
        error_message TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS incidents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
        started_at TEXT NOT NULL,
        confirmed_at TEXT NOT NULL,
        resolved_at TEXT,
        duration_seconds INTEGER CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
        failure_count INTEGER NOT NULL DEFAULT 1 CHECK (failure_count >= 1),
        last_status_code INTEGER,
        last_error_summary TEXT,
        down_notified INTEGER NOT NULL DEFAULT 0 CHECK (down_notified IN (0, 1)),
        recovery_notified INTEGER NOT NULL DEFAULT 0 CHECK (recovery_notified IN (0, 1)),
        status TEXT NOT NULL CHECK (status IN ('OPEN', 'RESOLVED'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS endpoint_state (
        endpoint_id TEXT PRIMARY KEY REFERENCES endpoints(id) ON DELETE CASCADE,
        current_status TEXT NOT NULL CHECK (current_status IN ('UNKNOWN', 'UP', 'DEGRADED', 'DOWN')),
        consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
        first_failure_at TEXT,
        last_checked_at TEXT,
        last_status_code INTEGER,
        last_response_time_ms REAL,
        active_incident_id INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
        endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
        event_type TEXT NOT NULL CHECK (event_type IN ('DOWNTIME', 'RECOVERY')),
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'FAILED')),
        attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
        last_attempt_at TEXT,
        next_retry_at TEXT,
        last_error TEXT,
        UNIQUE(incident_id, event_type)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_check_results_endpoint_time
        ON check_results(endpoint_id, checked_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_check_results_time
        ON check_results(checked_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_incidents_endpoint_status
        ON incidents(endpoint_id, status, confirmed_at DESC)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_incident_per_endpoint
        ON incidents(endpoint_id) WHERE status = 'OPEN'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_monitor_runs_finished
        ON monitor_runs(finished_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending
        ON notification_outbox(status, next_retry_at, created_at)
    """,
)


class DuplicateRunError(Exception):
    """Raised when a monitoring run with the same run_key has already been recorded."""


def get_connection(db_path: Path | str, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys enabled."""
    path = Path(db_path)
    if read_only:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("PRAGMA journal_mode = DELETE;")

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit transaction context manager with automatic rollback on error."""
    conn.execute("BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Apply idempotent schema migrations for existing databases."""
    incident_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(incidents)").fetchall()
    }
    if "last_status_code" not in incident_cols:
        conn.execute("ALTER TABLE incidents ADD COLUMN last_status_code INTEGER")


def init_db(conn: sqlite3.Connection) -> None:
    """Idempotently create all tables, indexes, and apply safe migrations."""
    with transaction(conn):
        for stmt in _SCHEMA_STATEMENTS:
            conn.execute(stmt)
        _apply_migrations(conn)


def sync_endpoints(
    conn: sqlite3.Connection,
    endpoints: tuple[EndpointConfig, ...],
    now_iso: str,
) -> None:
    """Sync configured endpoints into SQLite and ensure endpoint_state rows exist."""
    active_ids = [ep.id for ep in endpoints]

    with transaction(conn):
        for ep in endpoints:
            conn.execute(
                """
                INSERT INTO endpoints (
                    id, name, description, url, method, expected_statuses,
                    timeout_seconds, failure_threshold, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    url = excluded.url,
                    method = excluded.method,
                    expected_statuses = excluded.expected_statuses,
                    timeout_seconds = excluded.timeout_seconds,
                    failure_threshold = excluded.failure_threshold,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    ep.id,
                    ep.name,
                    ep.description,
                    ep.url,
                    ep.method,
                    json.dumps(list(ep.expected_statuses)),
                    ep.timeout_seconds,
                    ep.failure_threshold,
                    1 if ep.enabled else 0,
                    now_iso,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO endpoint_state (
                    endpoint_id, current_status, consecutive_failures, updated_at
                ) VALUES (?, 'UNKNOWN', 0, ?)
                """,
                (ep.id, now_iso),
            )

        if active_ids:
            placeholders = ", ".join("?" for _ in active_ids)
            conn.execute(
                f"UPDATE endpoints SET enabled = 0, updated_at = ? WHERE id NOT IN ({placeholders})",
                (now_iso, *active_ids),
            )


def create_monitor_run(
    conn: sqlite3.Connection,
    trigger_source: str,
    started_at: str,
    run_key: str | None = None,
) -> int:
    """Insert a new monitor_runs row, rejecting duplicate run_key values."""
    try:
        with transaction(conn):
            cursor = conn.execute(
                """
                INSERT INTO monitor_runs (run_key, started_at, trigger_source, status)
                VALUES (?, ?, ?, 'RUNNING')
                """,
                (run_key, started_at, trigger_source),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)
    except sqlite3.IntegrityError as exc:
        if run_key is not None and "run_key" in str(exc).lower():
            raise DuplicateRunError(f"Run with run_key '{run_key}' already exists.") from exc
        raise


def insert_check_results(
    conn: sqlite3.Connection,
    run_id: int,
    results: list[CheckResult],
) -> None:
    """Insert check_results rows within an existing transaction."""
    for res in results:
        conn.execute(
            """
            INSERT INTO check_results (
                run_id, endpoint_id, checked_at, status_code,
                response_time_ms, is_up, error_type, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                res.endpoint_id,
                res.checked_at,
                res.status_code,
                res.response_time_ms,
                1 if res.is_up else 0,
                res.error_type,
                res.error_message,
            ),
        )


def record_check_results(
    conn: sqlite3.Connection,
    run_id: int,
    results: list[CheckResult],
) -> None:
    """Persist check results and update basic latest check metadata in endpoint_state."""
    with transaction(conn):
        insert_check_results(conn, run_id, results)
        for res in results:
            conn.execute(
                """
                UPDATE endpoint_state
                SET last_checked_at = ?,
                    last_status_code = ?,
                    last_response_time_ms = ?,
                    updated_at = ?
                WHERE endpoint_id = ?
                """,
                (
                    res.checked_at,
                    res.status_code,
                    res.response_time_ms,
                    res.checked_at,
                    res.endpoint_id,
                ),
            )


def reconcile_stale_runs(
    conn: sqlite3.Connection,
    *,
    now_iso: str,
    max_age_minutes: int = 360,
) -> int:
    """Mark abandoned RUNNING runs older than max_age_minutes as FAILED.

    A crashed or interrupted monitoring process leaves its monitor_runs row in
    the RUNNING state forever. Reconciling at the start of the next cycle keeps
    run history honest without touching completed runs.
    """
    ref_dt = datetime.fromisoformat(
        now_iso[:-1] + "+00:00" if now_iso.endswith("Z") else now_iso
    )
    if ref_dt.tzinfo is None:
        ref_dt = ref_dt.replace(tzinfo=UTC)
    cutoff_iso = (ref_dt - timedelta(minutes=max_age_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with transaction(conn):
        cursor = conn.execute(
            """
            UPDATE monitor_runs
            SET status = 'FAILED',
                finished_at = ?,
                notes = CASE
                    WHEN notes IS NULL OR notes = '' THEN 'Reconciled as FAILED (interrupted run)'
                    ELSE notes
                END
            WHERE status = 'RUNNING' AND started_at < ?
            """,
            (now_iso, cutoff_iso),
        )
    return cursor.rowcount


def finalize_monitor_run(
    conn: sqlite3.Connection,
    run_id: int,
    finished_at: str,
    status: str,
    endpoints_checked: int,
    notes: str | None = None,
) -> None:
    """Mark a monitor_runs record as completed."""
    with transaction(conn):
        conn.execute(
            """
            UPDATE monitor_runs
            SET finished_at = ?,
                status = ?,
                endpoints_checked = ?,
                notes = ?
            WHERE id = ?
            """,
            (finished_at, status, endpoints_checked, notes, run_id),
        )


def prune_old_records(
    conn: sqlite3.Connection,
    retention_days: int = 90,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete check_results and orphaned monitor_runs older than retention_days.

    Active (OPEN) incidents are never deleted.
    """
    if retention_days < 30:
        raise ValueError("retention_days must be at least 30.")

    ref_now = now if now is not None else datetime.now(UTC)
    cutoff_iso = (ref_now - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with transaction(conn):
        checks_cur = conn.execute(
            "DELETE FROM check_results WHERE checked_at < ?",
            (cutoff_iso,),
        )
        runs_cur = conn.execute(
            """
            DELETE FROM monitor_runs
            WHERE finished_at IS NOT NULL
              AND finished_at < ?
              AND id NOT IN (SELECT DISTINCT run_id FROM check_results)
            """,
            (cutoff_iso,),
        )

    return {
        "deleted_checks": checks_cur.rowcount,
        "deleted_runs": runs_cur.rowcount,
    }


def enqueue_notification_event(
    conn: sqlite3.Connection,
    *,
    incident_id: int,
    endpoint_id: str,
    event_type: str,
    payload: dict[str, object],
    created_at: str,
) -> int | None:
    """Idempotently enqueue a notification event in the outbox.

    Returns the inserted row ID, or None if an event for (incident_id, event_type)
    already exists.
    """
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO notification_outbox (
            incident_id, endpoint_id, event_type, payload_json, created_at, status
        ) VALUES (?, ?, ?, ?, ?, 'PENDING')
        """,
        (incident_id, endpoint_id, event_type, json.dumps(payload), created_at),
    )
    if cursor.rowcount == 0:
        return None
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def get_pending_notifications(
    conn: sqlite3.Connection,
    *,
    now_iso: str,
    limit: int = 50,
) -> list[dict[str, object]]:
    """Fetch eligible PENDING notification outbox events ready for delivery."""
    rows = conn.execute(
        """
        SELECT id, incident_id, endpoint_id, event_type, payload_json,
               created_at, status, attempt_count, last_attempt_at,
               next_retry_at, last_error
        FROM notification_outbox
        WHERE status = 'PENDING'
          AND (next_retry_at IS NULL OR next_retry_at <= ?)
        ORDER BY created_at ASC, id ASC
        LIMIT ?
        """,
        (now_iso, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def mark_notification_sent(
    conn: sqlite3.Connection,
    *,
    notification_id: int,
    incident_id: int,
    event_type: str,
    attempted_at: str,
) -> None:
    """Mark an outbox event as SENT and update the corresponding incident flag."""
    with transaction(conn):
        conn.execute(
            """
            UPDATE notification_outbox
            SET status = 'SENT',
                attempt_count = attempt_count + 1,
                last_attempt_at = ?,
                next_retry_at = NULL,
                last_error = NULL
            WHERE id = ?
            """,
            (attempted_at, notification_id),
        )
        flag_col = "down_notified" if event_type == "DOWNTIME" else "recovery_notified"
        conn.execute(
            f"UPDATE incidents SET {flag_col} = 1 WHERE id = ?",
            (incident_id,),
        )


def record_notification_failure(
    conn: sqlite3.Connection,
    *,
    notification_id: int,
    attempted_at: str,
    next_retry_at: str | None,
    error_message: str,
    permanent: bool = False,
) -> None:
    """Record a failed delivery attempt, keeping status PENDING unless permanent."""
    new_status = "FAILED" if permanent else "PENDING"
    with transaction(conn):
        conn.execute(
            """
            UPDATE notification_outbox
            SET status = ?,
                attempt_count = attempt_count + 1,
                last_attempt_at = ?,
                next_retry_at = ?,
                last_error = ?
            WHERE id = ?
            """,
            (new_status, attempted_at, next_retry_at, error_message, notification_id),
        )


def create_consistent_snapshot(source_db: Path | str, snapshot_path: Path | str) -> Path:
    """Create a standalone, consistent SQLite snapshot using the SQLite backup API."""
    src = Path(source_db)
    dst = Path(snapshot_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    src_conn = get_connection(src, read_only=True)
    dst_conn = sqlite3.connect(dst, isolation_level=None)
    try:
        dst_conn.execute("PRAGMA journal_mode = DELETE;")
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    return dst
