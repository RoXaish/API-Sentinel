"""Tests for analytics queries, uptime calculations, and empty-DB handling."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import (
    create_monitor_run,
    finalize_monitor_run,
    record_check_results,
    sync_endpoints,
    transaction,
)
from api_sentinel.metrics import (
    get_active_incidents,
    get_endpoint_metrics,
    get_historical_checks,
    get_incident_counts,
    get_last_completed_run,
    get_latest_check,
    get_observed_incident_duration_seconds,
)
from api_sentinel.state_machine import apply_check_transition


def test_empty_database_returns_no_data(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    metrics = get_endpoint_metrics(db_conn, sample_endpoint.id, window="24h")
    assert metrics.has_data is False
    assert metrics.total_checks == 0
    assert metrics.observed_uptime_pct is None
    assert metrics.avg_response_time_ms is None
    assert metrics.median_response_time_ms is None
    assert metrics.p95_response_time_ms is None
    assert get_latest_check(db_conn, sample_endpoint.id) is None
    assert get_last_completed_run(db_conn) is None


def test_uptime_latency_and_time_window_filtering(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    sync_endpoints(db_conn, (sample_endpoint,), now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    # Inside 24h: 3 up (latencies 100, 200, 300), 1 down (latency 5000 should not affect success latency)
    # Outside 24h but inside 7d: 1 down (3 days ago)
    # Outside 7d but inside 30d: 1 up (15 days ago)
    samples = [
        (now - timedelta(hours=1), True, 200, 100.0),
        (now - timedelta(hours=2), True, 200, 200.0),
        (now - timedelta(hours=3), True, 200, 300.0),
        (now - timedelta(hours=4), False, 503, 5000.0),
        (now - timedelta(days=3), False, 500, 400.0),
        (now - timedelta(days=15), True, 200, 400.0),
    ]

    for idx, (ts, is_up, status_code, latency) in enumerate(samples, start=1):
        ts_iso = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        run_id = create_monitor_run(db_conn, "local", ts_iso, run_key=f"r-{idx}")
        record_check_results(
            db_conn,
            run_id,
            [CheckResult(sample_endpoint.id, ts_iso, status_code, latency, is_up)],
        )
        finalize_monitor_run(db_conn, run_id, ts_iso, "SUCCESS", 1)

    m_24h = get_endpoint_metrics(db_conn, sample_endpoint.id, window="24h", now=now)
    assert m_24h.has_data is True
    assert m_24h.total_checks == 4
    assert m_24h.successful_checks == 3
    assert m_24h.failed_checks == 1
    assert m_24h.observed_uptime_pct == 75.0
    assert m_24h.avg_response_time_ms == 200.0
    assert m_24h.median_response_time_ms == 200.0
    assert m_24h.p95_response_time_ms == 290.0

    m_7d = get_endpoint_metrics(db_conn, sample_endpoint.id, window="7d", now=now)
    assert m_7d.total_checks == 5
    assert m_7d.successful_checks == 3
    assert m_7d.observed_uptime_pct == 60.0

    m_30d = get_endpoint_metrics(db_conn, sample_endpoint.id, window="30d", now=now)
    assert m_30d.total_checks == 6
    assert m_30d.successful_checks == 4
    assert m_30d.observed_uptime_pct == 66.67

    hist_24h = get_historical_checks(db_conn, sample_endpoint.id, window="24h", now=now)
    assert len(hist_24h) == 4
    latest = get_latest_check(db_conn, sample_endpoint.id)
    assert latest is not None
    assert latest["response_time_ms"] == 100.0
    last_run = get_last_completed_run(db_conn)
    assert last_run is not None
    assert last_run["status"] == "SUCCESS"


def test_all_successful_and_all_failed_endpoint_metrics(
    db_conn: sqlite3.Connection,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    ep_ok = EndpointConfig(
        id="all-up", name="All Up", description="", url="https://api.github.com/"
    )
    ep_bad = EndpointConfig(
        id="all-down", name="All Down", description="", url="https://api.github.com/"
    )
    sync_endpoints(db_conn, (ep_ok, ep_bad), now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    samples = [
        (ep_ok.id, now - timedelta(hours=1), True, 200, 100.0),
        (ep_ok.id, now - timedelta(hours=2), True, 200, 300.0),
        (ep_bad.id, now - timedelta(hours=1), False, 503, 5000.0),
        (ep_bad.id, now - timedelta(hours=2), False, None, None),
    ]
    for idx, (ep_id, ts, is_up, status, latency) in enumerate(samples, start=1):
        ts_iso = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        run_id = create_monitor_run(db_conn, "local", ts_iso, run_key=f"all-{idx}")
        record_check_results(
            db_conn,
            run_id,
            [CheckResult(ep_id, ts_iso, status, latency, is_up)],
        )
        finalize_monitor_run(db_conn, run_id, ts_iso, "SUCCESS", 1)

    up_metrics = get_endpoint_metrics(db_conn, ep_ok.id, window="24h", now=now)
    assert up_metrics.observed_uptime_pct == 100.0
    assert up_metrics.failed_checks == 0
    assert up_metrics.avg_response_time_ms == 200.0
    assert up_metrics.median_response_time_ms == 200.0
    assert up_metrics.p95_response_time_ms == 290.0
    assert up_metrics.sample_coverage_pct == round((2 / 48) * 100, 2)

    down_metrics = get_endpoint_metrics(db_conn, ep_bad.id, window="24h", now=now)
    assert down_metrics.has_data is True
    assert down_metrics.observed_uptime_pct == 0.0
    assert down_metrics.successful_checks == 0
    assert down_metrics.avg_response_time_ms is None
    assert down_metrics.median_response_time_ms is None
    assert down_metrics.p95_response_time_ms is None


def test_window_boundary_is_inclusive_at_cutoff(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    sync_endpoints(db_conn, (sample_endpoint,), now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    boundary = now - timedelta(hours=24)
    just_outside = boundary - timedelta(seconds=1)
    for idx, ts in enumerate((boundary, just_outside), start=1):
        ts_iso = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        run_id = create_monitor_run(db_conn, "local", ts_iso, run_key=f"bound-{idx}")
        record_check_results(
            db_conn,
            run_id,
            [CheckResult(sample_endpoint.id, ts_iso, 200, 50.0, True)],
        )
        finalize_monitor_run(db_conn, run_id, ts_iso, "SUCCESS", 1)

    metrics = get_endpoint_metrics(db_conn, sample_endpoint.id, window="24h", now=now)
    assert metrics.total_checks == 1
    assert metrics.observed_uptime_pct == 100.0


def test_ongoing_incident_duration_and_counts(
    db_conn: sqlite3.Connection,
    sample_endpoint: EndpointConfig,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    ep = EndpointConfig(
        id=sample_endpoint.id,
        name=sample_endpoint.name,
        description="",
        url=sample_endpoint.url,
        failure_threshold=1,
    )
    sync_endpoints(db_conn, (ep,), now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    with transaction(db_conn):
        transition = apply_check_transition(
            db_conn,
            ep,
            CheckResult(ep.id, "2026-12-12T11:00:00Z", 503, 100.0, False),
        )

    assert get_incident_counts(db_conn, ep.id) == {"open": 1, "resolved": 0, "total": 1}
    open_incidents = get_active_incidents(db_conn, ep.id)
    assert len(open_incidents) == 1
    duration = get_observed_incident_duration_seconds(open_incidents[0], now=now)
    assert duration == 3600
    assert transition.incident_id == open_incidents[0]["id"]
