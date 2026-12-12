"""Tests for SQLite persistence, transactions, retention, and snapshots."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import (
    DuplicateRunError,
    create_consistent_snapshot,
    create_monitor_run,
    finalize_monitor_run,
    get_connection,
    init_db,
    prune_old_records,
    reconcile_stale_runs,
    record_check_results,
    sync_endpoints,
    transaction,
)


def test_idempotent_init_and_tables(tmp_db_path: Path) -> None:
    conn = get_connection(tmp_db_path)
    try:
        init_db(conn)
        init_db(conn)  # Second call must be idempotent
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {
            "endpoints",
            "monitor_runs",
            "check_results",
            "incidents",
            "endpoint_state",
        }.issubset(tables)
    finally:
        conn.close()


def test_duplicate_run_key_rejected(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    sync_endpoints(db_conn, (sample_endpoint,), "2026-12-12T00:00:00Z")
    run_id = create_monitor_run(
        db_conn,
        trigger_source="schedule",
        started_at="2026-12-12T00:00:00Z",
        run_key="gha-12345",
    )
    assert run_id >= 1

    with pytest.raises(DuplicateRunError):
        create_monitor_run(
            db_conn,
            trigger_source="schedule",
            started_at="2026-12-12T00:01:00Z",
            run_key="gha-12345",
        )


def test_transaction_rollback_on_error(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    sync_endpoints(db_conn, (sample_endpoint,), "2026-12-12T00:00:00Z")
    run_id = create_monitor_run(db_conn, "local", "2026-12-12T00:00:00Z")

    with pytest.raises(RuntimeError):
        with transaction(db_conn):
            db_conn.execute(
                """
                INSERT INTO check_results (run_id, endpoint_id, checked_at, status_code, response_time_ms, is_up)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, sample_endpoint.id, "2026-12-12T00:00:05Z", 200, 42.0, 1),
            )
            raise RuntimeError("Simulated mid-transaction failure")

    count = db_conn.execute("SELECT COUNT(*) AS c FROM check_results").fetchone()["c"]
    assert count == 0


def test_retention_pruning_preserves_recent_and_open_incidents(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    old_ts = (now - timedelta(days=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent_ts = (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

    sync_endpoints(db_conn, (sample_endpoint,), recent_ts)
    old_run = create_monitor_run(db_conn, "local", old_ts)
    recent_run = create_monitor_run(db_conn, "local", recent_ts)

    record_check_results(
        db_conn,
        old_run,
        [CheckResult(sample_endpoint.id, old_ts, 200, 50.0, True)],
    )
    finalize_monitor_run(db_conn, old_run, old_ts, "SUCCESS", 1)

    record_check_results(
        db_conn,
        recent_run,
        [CheckResult(sample_endpoint.id, recent_ts, 200, 60.0, True)],
    )
    finalize_monitor_run(db_conn, recent_run, recent_ts, "SUCCESS", 1)

    # Insert an active OPEN incident older than 90 days to verify it is preserved
    with transaction(db_conn):
        db_conn.execute(
            """
            INSERT INTO incidents (endpoint_id, started_at, confirmed_at, failure_count, status)
            VALUES (?, ?, ?, 2, 'OPEN')
            """,
            (sample_endpoint.id, old_ts, old_ts),
        )

    summary = prune_old_records(db_conn, retention_days=90, now=now)
    assert summary["deleted_checks"] == 1
    assert summary["deleted_runs"] == 1

    remaining_checks = db_conn.execute("SELECT COUNT(*) AS c FROM check_results").fetchone()["c"]
    open_incidents = db_conn.execute(
        "SELECT COUNT(*) AS c FROM incidents WHERE status = 'OPEN'"
    ).fetchone()["c"]
    assert remaining_checks == 1
    assert open_incidents == 1


def test_consistent_snapshot_has_no_wal_sidecar(
    tmp_path: Path,
    sample_endpoint: EndpointConfig,
) -> None:
    db_path = tmp_path / "live.db"
    snap_path = tmp_path / "snapshot.db"

    conn = get_connection(db_path)
    try:
        init_db(conn)
        sync_endpoints(conn, (sample_endpoint,), "2026-12-12T00:00:00Z")
        run_id = create_monitor_run(conn, "local", "2026-12-12T00:00:00Z")
        record_check_results(
            conn,
            run_id,
            [CheckResult(sample_endpoint.id, "2026-12-12T00:00:05Z", 200, 12.3, True)],
        )
        finalize_monitor_run(conn, run_id, "2026-12-12T00:00:10Z", "SUCCESS", 1)
    finally:
        conn.close()

    create_consistent_snapshot(db_path, snap_path)
    assert snap_path.is_file()
    assert not Path(f"{snap_path}-wal").exists()
    assert not Path(f"{snap_path}-shm").exists()

    ro_conn = get_connection(snap_path, read_only=True)
    try:
        integrity = ro_conn.execute("PRAGMA integrity_check;").fetchone()[0]
        fk_violations = ro_conn.execute("PRAGMA foreign_key_check;").fetchall()
        count = ro_conn.execute("SELECT COUNT(*) AS c FROM check_results").fetchone()["c"]
        assert integrity == "ok"
        assert fk_violations == []
        assert count == 1
    finally:
        ro_conn.close()


def test_foreign_keys_are_enforced(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    sync_endpoints(db_conn, (sample_endpoint,), "2026-12-12T00:00:00Z")
    run_id = create_monitor_run(db_conn, "local", "2026-12-12T00:00:00Z")

    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(
            """
            INSERT INTO check_results (run_id, endpoint_id, checked_at, is_up)
            VALUES (?, 'missing-endpoint', '2026-12-12T00:00:05Z', 1)
            """,
            (run_id,),
        )

    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(
            """
            INSERT INTO check_results (run_id, endpoint_id, checked_at, is_up)
            VALUES (999999, ?, '2026-12-12T00:00:05Z', 1)
            """,
            (sample_endpoint.id,),
        )


def test_only_one_open_incident_per_endpoint(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    sync_endpoints(db_conn, (sample_endpoint,), "2026-12-12T00:00:00Z")
    insert_sql = """
        INSERT INTO incidents (endpoint_id, started_at, confirmed_at, failure_count, status)
        VALUES (?, ?, ?, 2, 'OPEN')
    """
    with transaction(db_conn):
        db_conn.execute(
            insert_sql,
            (sample_endpoint.id, "2026-12-12T01:00:00Z", "2026-12-12T01:30:00Z"),
        )

    with pytest.raises(sqlite3.IntegrityError):
        with transaction(db_conn):
            db_conn.execute(
                insert_sql,
                (sample_endpoint.id, "2026-12-12T02:00:00Z", "2026-12-12T02:30:00Z"),
            )


def test_reconcile_stale_running_runs_marks_only_abandoned_runs_failed(
    db_conn: sqlite3.Connection,
) -> None:
    old_run = create_monitor_run(db_conn, "local", "2020-01-01T00:00:00Z")
    recent_run = create_monitor_run(db_conn, "local", "2026-12-12T11:30:00Z")

    reconciled = reconcile_stale_runs(
        db_conn,
        now_iso="2026-12-12T12:00:00Z",
        max_age_minutes=360,
    )
    assert reconciled == 1

    old = db_conn.execute(
        "SELECT status, finished_at, notes FROM monitor_runs WHERE id = ?", (old_run,)
    ).fetchone()
    recent = db_conn.execute(
        "SELECT status FROM monitor_runs WHERE id = ?", (recent_run,)
    ).fetchone()
    assert old["status"] == "FAILED"
    assert old["finished_at"] == "2026-12-12T12:00:00Z"
    assert "interrupted" in (old["notes"] or "").lower()
    assert recent["status"] == "RUNNING"


def test_idempotent_schema_migration_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = get_connection(db_path)
    try:
        # Simulate Phase 1 incidents table without last_status_code
        conn.execute(
            """
            CREATE TABLE endpoints (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT 'GET',
                expected_statuses TEXT NOT NULL,
                timeout_seconds INTEGER NOT NULL,
                failure_threshold INTEGER NOT NULL DEFAULT 2,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
                started_at TEXT NOT NULL,
                confirmed_at TEXT NOT NULL,
                resolved_at TEXT,
                duration_seconds INTEGER,
                failure_count INTEGER NOT NULL DEFAULT 1,
                last_error_summary TEXT,
                down_notified INTEGER NOT NULL DEFAULT 0,
                recovery_notified INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO endpoints (id, name, url, expected_statuses, timeout_seconds, updated_at) "
            "VALUES ('ep1', 'EP1', 'https://api.github.com/', '[200]', 10, '2026-12-12T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO incidents (endpoint_id, started_at, confirmed_at, status) "
            "VALUES ('ep1', '2026-12-12T00:00:00Z', '2026-12-12T00:30:00Z', 'OPEN')"
        )

        init_db(conn)
        init_db(conn)  # Re-run must be idempotent

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(incidents)").fetchall()}
        assert "last_status_code" in cols
        row = conn.execute("SELECT status FROM incidents WHERE endpoint_id = 'ep1'").fetchone()
        assert row["status"] == "OPEN"
    finally:
        conn.close()
