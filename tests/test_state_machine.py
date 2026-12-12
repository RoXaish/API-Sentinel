"""Tests for the endpoint state machine, incident lifecycle, and queries."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import (
    get_connection,
    init_db,
    prune_old_records,
    sync_endpoints,
    transaction,
)
from api_sentinel.metrics import (
    get_active_incidents,
    get_incident_counts,
    get_incidents,
    get_observed_incident_duration_seconds,
    get_resolved_incidents,
)
from api_sentinel.runner import run_monitoring_cycle
from api_sentinel.state_machine import apply_check_transition


def _ep(threshold: int = 2) -> EndpointConfig:
    return EndpointConfig(
        id="svc-a",
        name="Service A",
        description="Test service",
        url="https://api.github.com/",
        failure_threshold=threshold,
    )


def _apply(
    conn: sqlite3.Connection,
    ep: EndpointConfig,
    ts: str,
    *,
    is_up: bool,
    status_code: int | None = None,
    rt: float | None = 50.0,
    error_type: str | None = None,
    error_msg: str | None = None,
):
    check = CheckResult(
        endpoint_id=ep.id,
        checked_at=ts,
        status_code=status_code if status_code is not None else (200 if is_up else 503),
        response_time_ms=rt,
        is_up=is_up,
        error_type=error_type,
        error_message=error_msg,
    )
    with transaction(conn):
        return apply_check_transition(conn, ep, check)


def test_initial_unknown_and_up_transitions(db_conn: sqlite3.Connection) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    state = db_conn.execute(
        "SELECT current_status FROM endpoint_state WHERE endpoint_id = ?", (ep.id,)
    ).fetchone()
    assert state["current_status"] == "UNKNOWN"

    t1 = _apply(db_conn, ep, "2026-12-12T00:30:00Z", is_up=True)
    assert t1.previous_status == "UNKNOWN"
    assert t1.new_status == "UP"
    assert t1.event_type is None


def test_degraded_recovery_does_not_create_incident_or_alert(db_conn: sqlite3.Connection) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    _apply(db_conn, ep, "2026-12-12T00:30:00Z", is_up=True)
    t_deg = _apply(
        db_conn, ep, "2026-12-12T01:00:00Z", is_up=False, error_type="Timeout", error_msg="Timed out"
    )
    assert t_deg.new_status == "DEGRADED"
    assert t_deg.incident_id is None

    t_up = _apply(db_conn, ep, "2026-12-12T01:30:00Z", is_up=True)
    assert t_up.previous_status == "DEGRADED"
    assert t_up.new_status == "UP"
    assert t_up.event_type is None

    assert get_incident_counts(db_conn, ep.id)["total"] == 0
    outbox_count = db_conn.execute("SELECT COUNT(*) AS c FROM notification_outbox").fetchone()["c"]
    assert outbox_count == 0


@pytest.mark.parametrize("threshold", [1, 2, 3])
def test_failure_thresholds_1_2_3(db_conn: sqlite3.Connection, threshold: int) -> None:
    ep = _ep(threshold=threshold)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    base = datetime(2026, 12, 12, 1, 0, 0, tzinfo=UTC)
    for idx in range(1, threshold + 1):
        ts = (base + timedelta(minutes=30 * idx)).strftime("%Y-%m-%dT%H:%M:%SZ")
        tr = _apply(
            db_conn,
            ep,
            ts,
            is_up=False,
            status_code=503,
            error_type="UnexpectedStatus",
            error_msg="HTTP 503",
        )
        if idx < threshold:
            assert tr.new_status == "DEGRADED"
            assert tr.incident_id is None
        else:
            assert tr.new_status == "DOWN"
            assert tr.incident_id is not None
            assert tr.event_type == "DOWNTIME"


def test_gap_exceeding_75_minutes_resets_degraded_but_not_open_incident(
    db_conn: sqlite3.Connection,
) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    # Single failure -> DEGRADED
    _apply(db_conn, ep, "2026-12-12T01:00:00Z", is_up=False)
    # 90-minute gap -> failure streak resets, so next failure stays DEGRADED (not DOWN)
    t_after_gap = _apply(db_conn, ep, "2026-12-12T02:30:00Z", is_up=False)
    assert t_after_gap.new_status == "DEGRADED"

    # Second consecutive failure 30m later -> DOWN
    t_down = _apply(db_conn, ep, "2026-12-12T03:00:00Z", is_up=False)
    assert t_down.new_status == "DOWN"

    # Large gap (3 hours) while DOWN must NOT auto-resolve the OPEN incident
    t_still_down = _apply(db_conn, ep, "2026-12-12T06:00:00Z", is_up=False)
    assert t_still_down.new_status == "DOWN"
    assert len(get_active_incidents(db_conn, ep.id)) == 1


def test_out_of_order_check_does_not_overwrite_newer_state(db_conn: sqlite3.Connection) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    _apply(db_conn, ep, "2026-12-12T02:00:00Z", is_up=True)
    # Older failure arrives out of order
    t_old = _apply(db_conn, ep, "2026-12-12T01:00:00Z", is_up=False)
    assert t_old.applied is False
    assert t_old.reason == "out_of_order"

    state = db_conn.execute(
        "SELECT current_status, consecutive_failures FROM endpoint_state WHERE endpoint_id = ?",
        (ep.id,),
    ).fetchone()
    assert state["current_status"] == "UP"
    assert state["consecutive_failures"] == 0


def test_persistent_state_across_reconnection(tmp_db_path: Path) -> None:
    ep = _ep(threshold=2)
    conn1 = get_connection(tmp_db_path)
    init_db(conn1)
    sync_endpoints(conn1, (ep,), "2026-12-12T00:00:00Z")
    _apply(conn1, ep, "2026-12-12T00:30:00Z", is_up=False)
    conn1.close()

    conn2 = get_connection(tmp_db_path)
    try:
        t2 = _apply(conn2, ep, "2026-12-12T01:00:00Z", is_up=False)
        assert t2.new_status == "DOWN"
        assert len(get_active_incidents(conn2, ep.id)) == 1
    finally:
        conn2.close()


def test_deterministic_full_incident_lifecycle_sequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate UP -> DEGRADED -> DOWN -> DOWN -> UP via runner and verify exact DB state."""
    cfg = tmp_path / "endpoints.yaml"
    cfg.write_text(
        """
endpoints:
  - id: vellelog-test
    name: "VelleLog Test"
    url: "https://api.github.com/"
    expected_statuses: [200]
    timeout_seconds: 10
    failure_threshold: 2
    enabled: true
""",
        encoding="utf-8",
    )
    db_path = tmp_path / "lifecycle.db"

    sequence = [200, 503, 503, 500, 200]
    timestamps = [
        "2026-12-12T01:00:00Z",
        "2026-12-12T01:30:00Z",
        "2026-12-12T02:00:00Z",
        "2026-12-12T02:30:00Z",
        "2026-12-12T03:00:00Z",
    ]
    observed_statuses: list[str] = []

    for idx, (status_code, ts) in enumerate(zip(sequence, timestamps, strict=True), start=1):
        monkeypatch.setattr("api_sentinel.runner.utc_now_iso", lambda t=ts: t)
        monkeypatch.setattr("api_sentinel.checker.utc_now_iso", lambda t=ts: t)

        def fake_request(self, method, url, sc=status_code, **kwargs):
            resp = MagicMock()
            resp.status_code = sc
            return resp

        monkeypatch.setattr(requests.Session, "request", fake_request)

        summary = run_monitoring_cycle(cfg, db_path, run_key=f"seq-{idx}")
        assert summary["status"] == "SUCCESS"
        transitions = summary["transitions"]
        assert len(transitions) == 1
        observed_statuses.append(transitions[0].new_status)

    assert observed_statuses == ["UP", "DEGRADED", "DOWN", "DOWN", "UP"]

    conn = get_connection(db_path, read_only=True)
    try:
        counts = get_incident_counts(conn, "vellelog-test")
        assert counts == {"open": 0, "resolved": 1, "total": 1}

        resolved = get_resolved_incidents(conn, "vellelog-test")
        assert len(resolved) == 1
        inc = resolved[0]
        assert inc["started_at"] == "2026-12-12T01:30:00Z"
        assert inc["confirmed_at"] == "2026-12-12T02:00:00Z"
        assert inc["resolved_at"] == "2026-12-12T03:00:00Z"
        assert inc["failure_count"] == 3
        assert get_observed_incident_duration_seconds(inc) == 5400

        filtered = get_incidents(conn, endpoint_id="vellelog-test", status="RESOLVED")
        assert len(filtered) == 1

        outbox = conn.execute(
            "SELECT event_type, status FROM notification_outbox ORDER BY id ASC"
        ).fetchall()
        assert [(r["event_type"], r["status"]) for r in outbox] == [
            ("DOWNTIME", "PENDING"),
            ("RECOVERY", "PENDING"),
        ]
    finally:
        conn.close()


def test_retention_preserves_open_incidents_and_pending_notifications(
    db_conn: sqlite3.Connection,
) -> None:
    ep = _ep(threshold=1)
    old_ts = "2026-01-01T00:00:00Z"
    sync_endpoints(db_conn, (ep,), old_ts)
    tr = _apply(db_conn, ep, old_ts, is_up=False)
    assert tr.event_type == "DOWNTIME"

    prune_old_records(
        db_conn,
        retention_days=90,
        now=datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC),
    )

    assert len(get_active_incidents(db_conn, ep.id)) == 1
    pending = db_conn.execute(
        "SELECT COUNT(*) AS c FROM notification_outbox WHERE status = 'PENDING'"
    ).fetchone()["c"]
    assert pending == 1
