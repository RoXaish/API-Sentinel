"""Tests for notification outbox deduplication and Discord webhook delivery."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
import requests

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import enqueue_notification_event, sync_endpoints, transaction
from api_sentinel.notifier import (
    COLOR_DOWNTIME,
    COLOR_RECOVERY,
    MAX_OUTBOX_ATTEMPTS,
    build_discord_payload,
    dispatch_pending_notifications,
)
from api_sentinel.runner import main
from api_sentinel.state_machine import apply_check_transition


def _create_downtime_and_recovery(conn: sqlite3.Connection) -> tuple[EndpointConfig, int]:
    ep = EndpointConfig(
        id="svc-discord",
        name="Discord Test Service",
        description="",
        url="https://api.github.com/",
        failure_threshold=1,
    )
    sync_endpoints(conn, (ep,), "2026-12-12T00:00:00Z")
    with transaction(conn):
        t_down = apply_check_transition(
            conn,
            ep,
            CheckResult(
                endpoint_id=ep.id,
                checked_at="2026-12-12T01:00:00Z",
                status_code=503,
                response_time_ms=120.0,
                is_up=False,
                error_type="UnexpectedStatus",
                error_message="HTTP 503",
            ),
        )
    assert t_down.incident_id is not None
    return ep, t_down.incident_id


def test_notification_outbox_deduplication(db_conn: sqlite3.Connection) -> None:
    ep, incident_id = _create_downtime_and_recovery(db_conn)
    with transaction(db_conn):
        dup = enqueue_notification_event(
            db_conn,
            incident_id=incident_id,
            endpoint_id=ep.id,
            event_type="DOWNTIME",
            payload={"incident_id": incident_id},
            created_at="2026-12-12T01:05:00Z",
        )
    assert dup is None
    count = db_conn.execute("SELECT COUNT(*) AS c FROM notification_outbox").fetchone()["c"]
    assert count == 1


def test_payload_sanitization_and_allowed_mentions() -> None:
    down_payload = build_discord_payload(
        "DOWNTIME",
        {
            "service_name": "VelleLog",
            "incident_id": 7,
            "status_code": 502,
            "error_summary": "UnexpectedStatus: HTTP 502",
            "consecutive_failures": 2,
            "first_failure_at": "2026-12-12T01:00:00Z",
            "confirmed_at": "2026-12-12T01:30:00Z",
        },
    )
    assert down_payload["allowed_mentions"] == {"parse": []}
    assert down_payload["embeds"][0]["color"] == COLOR_DOWNTIME

    rec_payload = build_discord_payload(
        "RECOVERY",
        {
            "service_name": "VelleLog",
            "incident_id": 7,
            "status_code": 200,
            "response_time_ms": 215.4,
            "observed_duration_seconds": 1800,
            "recovered_at": "2026-12-12T02:00:00Z",
        },
    )
    assert rec_payload["allowed_mentions"] == {"parse": []}
    assert rec_payload["embeds"][0]["color"] == COLOR_RECOVERY


def test_successful_webhook_delivery_updates_outbox_and_incident(
    db_conn: sqlite3.Connection,
) -> None:
    _, incident_id = _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    mock_resp = MagicMock()
    mock_resp.status_code = 204
    mock_session.post.return_value = mock_resp

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=lambda _: None,
    )

    assert summary.sent == 1
    assert summary.failed == 0
    row = db_conn.execute("SELECT status, attempt_count FROM notification_outbox").fetchone()
    assert row["status"] == "SENT"
    assert row["attempt_count"] == 1
    inc = db_conn.execute("SELECT down_notified FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    assert inc["down_notified"] == 1


def test_discord_rate_limit_429_retries_and_succeeds(db_conn: sqlite3.Connection) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)

    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.headers = {"Retry-After": "1"}

    resp_204 = MagicMock()
    resp_204.status_code = 204

    mock_session.post.side_effect = [resp_429, resp_204]
    sleeps: list[float] = []

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=sleeps.append,
    )

    assert summary.sent == 1
    assert sleeps == [1.0]


def test_webhook_timeout_defers_then_marks_permanent_failure(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    mock_session.post.side_effect = requests.exceptions.Timeout("timed out")

    now = datetime(2026, 12, 12, 2, 0, 0, tzinfo=UTC)
    for attempt in range(1, MAX_OUTBOX_ATTEMPTS + 1):
        # Advance clock past next_retry_at for subsequent attempts
        run_now = datetime.fromtimestamp(now.timestamp() + attempt * 7200, tz=UTC)
        summary = dispatch_pending_notifications(
            db_conn,
            webhook_url="https://discord.com/api/webhooks/123/abc",
            now=run_now,
            session=mock_session,
            sleep_fn=lambda _: None,
        )
        if attempt < MAX_OUTBOX_ATTEMPTS:
            assert summary.deferred == 1
            assert summary.failed == 0
        else:
            assert summary.failed == 1

    row = db_conn.execute("SELECT status, attempt_count, last_error FROM notification_outbox").fetchone()
    assert row["status"] == "FAILED"
    assert row["attempt_count"] == MAX_OUTBOX_ATTEMPTS
    assert "timed out" in (row["last_error"] or "").lower()


def test_missing_webhook_url_retains_pending_notifications(
    db_conn: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_downtime_and_recovery(db_conn)
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)

    summary = dispatch_pending_notifications(db_conn)
    assert summary.skipped_no_webhook is True
    assert summary.pending_found == 1
    assert summary.sent == 0

    count = db_conn.execute(
        "SELECT COUNT(*) AS c FROM notification_outbox WHERE status = 'PENDING'"
    ).fetchone()["c"]
    assert count == 1


def test_dry_run_previews_without_sending_or_mutating(
    db_conn: sqlite3.Connection,
    tmp_db_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_downtime_and_recovery(db_conn)

    summary = dispatch_pending_notifications(db_conn, dry_run=True)
    assert summary.dry_run is True
    assert summary.pending_found == 1
    assert len(summary.previews) == 1
    assert summary.previews[0]["allowed_mentions"] == {"parse": []}

    # Also test CLI --dry-run-notify --notify-only
    exit_code = main(["--db", str(tmp_db_path), "--notify-only", "--dry-run-notify"])
    assert exit_code == 0
    captured = capsys.readouterr()
    assert "Dry-run notifications: 1 pending event(s)" in captured.out
    assert '"allowed_mentions"' in captured.out

    # Outbox remains untouched
    row = db_conn.execute("SELECT status, attempt_count FROM notification_outbox").fetchone()
    assert row["status"] == "PENDING"
    assert row["attempt_count"] == 0


def test_delayed_recovery_notification_uses_frozen_payload(
    db_conn: sqlite3.Connection,
) -> None:
    ep = EndpointConfig(
        id="frozen-ep",
        name="Frozen Service",
        description="",
        url="https://api.github.com/",
        failure_threshold=1,
    )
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

    # Mutating the incident after the recovery event was queued must not alter
    # the payload that is eventually delivered.
    with transaction(db_conn):
        db_conn.execute(
            "UPDATE incidents SET failure_count = 999, last_error_summary = 'MUTATED', "
            "duration_seconds = 1 WHERE id = ?",
            (t_down.incident_id,),
        )

    summary = dispatch_pending_notifications(db_conn, dry_run=True)
    recovery = next(
        p for p in summary.previews if "Service Recovered" in str(p["embeds"][0]["title"])
    )
    fields = {f["name"]: f["value"] for f in recovery["embeds"][0]["fields"]}
    assert fields["Observed Duration"] == "1h 0m"
    assert fields["Recovered At (UTC)"] == "2026-12-12T02:00:00Z"
    assert fields["HTTP Status"] == "200"


def test_permanent_4xx_marks_notification_failed_without_retry(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    resp = MagicMock()
    resp.status_code = 404
    mock_session.post.return_value = resp

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=lambda _: None,
    )
    assert summary.failed == 1
    assert summary.deferred == 0
    assert mock_session.post.call_count == 1
    row = db_conn.execute(
        "SELECT status, attempt_count, next_retry_at FROM notification_outbox"
    ).fetchone()
    assert row["status"] == "FAILED"
    assert row["attempt_count"] == 1
    assert row["next_retry_at"] is None


def test_server_error_retries_then_defers_with_backoff(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    resp = MagicMock()
    resp.status_code = 500
    mock_session.post.return_value = resp
    sleeps: list[float] = []

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=sleeps.append,
    )
    assert summary.deferred == 1
    assert sleeps == [1.0, 2.0]
    assert mock_session.post.call_count == 3
    row = db_conn.execute(
        "SELECT status, attempt_count, next_retry_at FROM notification_outbox"
    ).fetchone()
    assert row["status"] == "PENDING"
    assert row["attempt_count"] == 1
    assert row["next_retry_at"] is not None


def test_rate_limit_with_long_retry_after_defers_without_sleeping(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    resp = MagicMock()
    resp.status_code = 429
    resp.headers = {"Retry-After": "120"}
    mock_session.post.return_value = resp
    sleeps: list[float] = []

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=sleeps.append,
    )
    assert summary.deferred == 1
    assert sleeps == []
    row = db_conn.execute(
        "SELECT status, last_error, next_retry_at FROM notification_outbox"
    ).fetchone()
    assert row["status"] == "PENDING"
    assert "retry_after" in (row["last_error"] or "")
    assert row["next_retry_at"] is not None


def test_rate_limit_uses_json_retry_after_and_then_succeeds(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)
    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.headers = {}
    resp_429.json.return_value = {"retry_after": 5}
    resp_204 = MagicMock()
    resp_204.status_code = 204
    mock_session.post.side_effect = [resp_429, resp_204]
    sleeps: list[float] = []

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="https://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=sleeps.append,
    )
    assert summary.sent == 1
    assert sleeps == [5.0]


def test_non_https_webhook_is_not_used(
    db_conn: sqlite3.Connection,
) -> None:
    _create_downtime_and_recovery(db_conn)
    mock_session = MagicMock(spec=requests.Session)

    summary = dispatch_pending_notifications(
        db_conn,
        webhook_url="http://discord.com/api/webhooks/123/abc",
        session=mock_session,
        sleep_fn=lambda _: None,
    )
    assert summary.skipped_no_webhook is True
    assert summary.sent == 0
    assert mock_session.post.call_count == 0
