"""Focused backend regression tests for Phase 04 verification."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import prune_old_records, sync_endpoints, transaction
from api_sentinel.metrics import get_observed_incident_duration_seconds
from api_sentinel.notifier import build_discord_payload, format_duration_human
from api_sentinel.state_machine import apply_check_transition


def _ep(threshold: int = 2) -> EndpointConfig:
    return EndpointConfig(
        id="reg-ep",
        name="Regression Service",
        description="",
        url="https://api.github.com/",
        failure_threshold=threshold,
    )


def test_duplicate_equal_timestamp_check_does_not_increment_failures(
    db_conn: sqlite3.Connection,
) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    check = CheckResult(ep.id, "2026-12-12T01:00:00Z", 503, 100.0, False, "UnexpectedStatus", "HTTP 503")
    with transaction(db_conn):
        t1 = apply_check_transition(db_conn, ep, check)
        t2 = apply_check_transition(db_conn, ep, check)

    assert t1.applied is True
    assert t1.new_status == "DEGRADED"
    assert t2.applied is False
    assert t2.reason == "duplicate_timestamp"

    state = db_conn.execute(
        "SELECT current_status, consecutive_failures FROM endpoint_state WHERE endpoint_id = ?",
        (ep.id,),
    ).fetchone()
    assert state["current_status"] == "DEGRADED"
    assert state["consecutive_failures"] == 1


def test_delayed_notification_payload_preserves_event_snapshot(
    db_conn: sqlite3.Connection,
) -> None:
    ep = _ep(threshold=2)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    with transaction(db_conn):
        apply_check_transition(db_conn, ep, CheckResult(ep.id, "2026-12-12T01:00:00Z", 503, 100.0, False))
        t_down = apply_check_transition(db_conn, ep, CheckResult(ep.id, "2026-12-12T01:30:00Z", 503, 100.0, False))
        # Subsequent failure mutates incidents.failure_count to 3 and changes error_summary
        apply_check_transition(db_conn, ep, CheckResult(ep.id, "2026-12-12T02:00:00Z", 500, 100.0, False, "UnexpectedStatus", "HTTP 500"))

    outbox = db_conn.execute(
        "SELECT payload_json FROM notification_outbox WHERE incident_id = ? AND event_type = 'DOWNTIME'",
        (t_down.incident_id,),
    ).fetchone()
    payload = json.loads(outbox["payload_json"])
    assert payload["consecutive_failures"] == 2
    assert payload["status_code"] == 503


def test_observed_duration_consistent_across_db_metrics_and_notifier(
    db_conn: sqlite3.Connection,
) -> None:
    ep = _ep(threshold=1)
    sync_endpoints(db_conn, (ep,), "2026-12-12T00:00:00Z")

    with transaction(db_conn):
        t_down = apply_check_transition(
            db_conn,
            ep,
            CheckResult(ep.id, "2026-12-12T01:00:00Z", 503, 100.0, False),
        )
        apply_check_transition(
            db_conn,
            ep,
            CheckResult(ep.id, "2026-12-12T02:00:00Z", 200, 80.0, True),
        )

    inc = dict(
        db_conn.execute("SELECT * FROM incidents WHERE id = ?", (t_down.incident_id,)).fetchone()
    )
    assert inc["duration_seconds"] == 3600
    assert get_observed_incident_duration_seconds(inc) == 3600

    rec_outbox = db_conn.execute(
        "SELECT payload_json FROM notification_outbox WHERE incident_id = ? AND event_type = 'RECOVERY'",
        (t_down.incident_id,),
    ).fetchone()
    rec_payload = json.loads(rec_outbox["payload_json"])
    assert rec_payload["observed_duration_seconds"] == 3600
    discord_msg = build_discord_payload("RECOVERY", rec_payload)
    dur_field = next(f for f in discord_msg["embeds"][0]["fields"] if f["name"] == "Observed Duration")
    assert dur_field["value"] == format_duration_human(3600) == "1h 0m"


def test_pending_notifications_survive_retention_cleanup(db_conn: sqlite3.Connection) -> None:
    ep = _ep(threshold=1)
    old_ts = "2026-01-01T00:00:00Z"
    sync_endpoints(db_conn, (ep,), old_ts)
    with transaction(db_conn):
        apply_check_transition(db_conn, ep, CheckResult(ep.id, old_ts, 503, 100.0, False))

    prune_old_records(db_conn, retention_days=90, now=datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC))
    pending = db_conn.execute(
        "SELECT COUNT(*) AS c FROM notification_outbox WHERE status = 'PENDING'"
    ).fetchone()["c"]
    assert pending == 1
