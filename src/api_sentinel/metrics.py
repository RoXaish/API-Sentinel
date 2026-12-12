"""Reusable SQLite analytics and observed-uptime queries for API Sentinel."""

from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

WINDOW_HOURS: dict[str, int] = {
    "24h": 24,
    "7d": 24 * 7,
    "30d": 24 * 30,
}


@dataclass(frozen=True, slots=True)
class EndpointMetrics:
    """Observed availability and latency statistics for a single endpoint window."""

    endpoint_id: str
    window: str
    total_checks: int
    successful_checks: int
    failed_checks: int
    observed_uptime_pct: float | None
    avg_response_time_ms: float | None
    median_response_time_ms: float | None
    p95_response_time_ms: float | None
    has_data: bool
    sample_coverage_pct: float | None = None


def expected_checks_for_window(window: str, check_interval_minutes: int = 30) -> int:
    """Return the nominal number of samples expected in a window at a fixed cadence."""
    if window not in WINDOW_HOURS:
        raise ValueError(f"Unsupported window '{window}'. Expected one of {list(WINDOW_HOURS)}.")
    if check_interval_minutes <= 0:
        raise ValueError("check_interval_minutes must be positive.")
    return (WINDOW_HOURS[window] * 60) // check_interval_minutes


def compute_sample_coverage(
    window: str,
    total_checks: int,
    check_interval_minutes: int = 30,
) -> float:
    """Return recorded-vs-expected sample coverage percentage for a window (0-100)."""
    expected = expected_checks_for_window(window, check_interval_minutes)
    if expected <= 0:
        return 0.0
    return round(min(100.0, (total_checks / expected) * 100.0), 2)


def _window_cutoff_iso(window: str, now: datetime | None = None) -> str:
    if window not in WINDOW_HOURS:
        raise ValueError(f"Unsupported window '{window}'. Expected one of {list(WINDOW_HOURS)}.")
    ref_now = now if now is not None else datetime.now(UTC)
    cutoff = ref_now - timedelta(hours=WINDOW_HOURS[window])
    return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile (0 <= pct <= 100) on a non-empty sorted list."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def get_latest_check(conn: sqlite3.Connection, endpoint_id: str) -> dict[str, object] | None:
    """Return the most recent check_results row for an endpoint, or None if none exist."""
    row = conn.execute(
        """
        SELECT id, run_id, endpoint_id, checked_at, status_code,
               response_time_ms, is_up, error_type, error_message
        FROM check_results
        WHERE endpoint_id = ?
        ORDER BY checked_at DESC, id DESC
        LIMIT 1
        """,
        (endpoint_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_latest_checks_all(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """Return the latest check result for every endpoint that has at least one check."""
    rows = conn.execute(
        """
        SELECT cr.id, cr.run_id, cr.endpoint_id, cr.checked_at, cr.status_code,
               cr.response_time_ms, cr.is_up, cr.error_type, cr.error_message
        FROM check_results cr
        INNER JOIN (
            SELECT endpoint_id, MAX(id) AS max_id
            FROM check_results
            GROUP BY endpoint_id
        ) latest ON cr.id = latest.max_id
        ORDER BY cr.endpoint_id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def get_historical_checks(
    conn: sqlite3.Connection,
    endpoint_id: str,
    window: str = "24h",
    now: datetime | None = None,
) -> list[dict[str, object]]:
    """Return historical checks for an endpoint within the specified time window."""
    cutoff_iso = _window_cutoff_iso(window, now=now)
    rows = conn.execute(
        """
        SELECT id, run_id, endpoint_id, checked_at, status_code,
               response_time_ms, is_up, error_type, error_message
        FROM check_results
        WHERE endpoint_id = ? AND checked_at >= ?
        ORDER BY checked_at ASC, id ASC
        """,
        (endpoint_id, cutoff_iso),
    ).fetchall()
    return [dict(row) for row in rows]


def get_last_completed_run(conn: sqlite3.Connection) -> dict[str, object] | None:
    """Return the most recently completed monitor_runs row, or None if none exist."""
    row = conn.execute(
        """
        SELECT id, run_key, started_at, finished_at, trigger_source,
               status, endpoints_checked, notes
        FROM monitor_runs
        WHERE status IN ('SUCCESS', 'PARTIAL_ERROR') AND finished_at IS NOT NULL
        ORDER BY finished_at DESC, id DESC
        LIMIT 1
        """
    ).fetchone()
    return dict(row) if row is not None else None


def get_endpoint_metrics(
    conn: sqlite3.Connection,
    endpoint_id: str,
    window: str = "24h",
    now: datetime | None = None,
    *,
    check_interval_minutes: int = 30,
) -> EndpointMetrics:
    """Compute observed uptime and response-time statistics for an endpoint window.

    Observed uptime is computed strictly as successful_checks / total_checks.
    When zero checks exist in the window, returns has_data=False and None metrics
    rather than assuming 0% or 100% uptime.
    """
    cutoff_iso = _window_cutoff_iso(window, now=now)
    rows = conn.execute(
        """
        SELECT is_up, response_time_ms
        FROM check_results
        WHERE endpoint_id = ? AND checked_at >= ?
        """,
        (endpoint_id, cutoff_iso),
    ).fetchall()

    total_checks = len(rows)
    if total_checks == 0:
        return EndpointMetrics(
            endpoint_id=endpoint_id,
            window=window,
            total_checks=0,
            successful_checks=0,
            failed_checks=0,
            observed_uptime_pct=None,
            avg_response_time_ms=None,
            median_response_time_ms=None,
            p95_response_time_ms=None,
            has_data=False,
            sample_coverage_pct=0.0,
        )

    successful_checks = sum(1 for row in rows if row["is_up"] == 1)
    failed_checks = total_checks - successful_checks
    observed_uptime_pct = round((successful_checks / total_checks) * 100.0, 2)

    success_latencies = sorted(
        float(row["response_time_ms"])
        for row in rows
        if row["is_up"] == 1 and row["response_time_ms"] is not None
    )

    if success_latencies:
        avg_ms = round(statistics.fmean(success_latencies), 2)
        median_ms = round(statistics.median(success_latencies), 2)
        p95_ms = round(_percentile(success_latencies, 95.0), 2)
    else:
        avg_ms = None
        median_ms = None
        p95_ms = None

    return EndpointMetrics(
        endpoint_id=endpoint_id,
        window=window,
        total_checks=total_checks,
        successful_checks=successful_checks,
        failed_checks=failed_checks,
        observed_uptime_pct=observed_uptime_pct,
        avg_response_time_ms=avg_ms,
        median_response_time_ms=median_ms,
        p95_response_time_ms=p95_ms,
        has_data=True,
        sample_coverage_pct=compute_sample_coverage(window, total_checks, check_interval_minutes),
    )


def get_active_incidents(
    conn: sqlite3.Connection,
    endpoint_id: str | None = None,
) -> list[dict[str, object]]:
    """Return currently OPEN incidents, optionally filtered by endpoint_id."""
    if endpoint_id is not None:
        rows = conn.execute(
            """
            SELECT * FROM incidents
            WHERE status = 'OPEN' AND endpoint_id = ?
            ORDER BY confirmed_at DESC, id DESC
            """,
            (endpoint_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM incidents
            WHERE status = 'OPEN'
            ORDER BY confirmed_at DESC, id DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_resolved_incidents(
    conn: sqlite3.Connection,
    endpoint_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, object]]:
    """Return RESOLVED incidents ordered from newest to oldest."""
    if endpoint_id is not None:
        rows = conn.execute(
            """
            SELECT * FROM incidents
            WHERE status = 'RESOLVED' AND endpoint_id = ?
            ORDER BY resolved_at DESC, id DESC
            LIMIT ?
            """,
            (endpoint_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM incidents
            WHERE status = 'RESOLVED'
            ORDER BY resolved_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_incidents(
    conn: sqlite3.Connection,
    *,
    endpoint_id: str | None = None,
    status: str | None = None,
    window: str | None = None,
    now: datetime | None = None,
) -> list[dict[str, object]]:
    """Filter historical incidents by endpoint, status, and optional time window."""
    clauses: list[str] = []
    params: list[object] = []

    if endpoint_id is not None:
        clauses.append("endpoint_id = ?")
        params.append(endpoint_id)
    if status is not None:
        if status not in ("OPEN", "RESOLVED"):
            raise ValueError(f"Invalid incident status '{status}'.")
        clauses.append("status = ?")
        params.append(status)
    if window is not None:
        clauses.append("confirmed_at >= ?")
        params.append(_window_cutoff_iso(window, now=now))

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM incidents {where_sql} ORDER BY confirmed_at DESC, id DESC",
        tuple(params),
    ).fetchall()
    return [dict(row) for row in rows]


def get_incident_counts(
    conn: sqlite3.Connection,
    endpoint_id: str | None = None,
) -> dict[str, int]:
    """Return counts of open, resolved, and total incidents."""
    if endpoint_id is not None:
        row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_count,
                SUM(CASE WHEN status = 'RESOLVED' THEN 1 ELSE 0 END) AS resolved_count,
                COUNT(*) AS total_count
            FROM incidents
            WHERE endpoint_id = ?
            """,
            (endpoint_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_count,
                SUM(CASE WHEN status = 'RESOLVED' THEN 1 ELSE 0 END) AS resolved_count,
                COUNT(*) AS total_count
            FROM incidents
            """
        ).fetchone()

    assert row is not None
    return {
        "open": int(row["open_count"] or 0),
        "resolved": int(row["resolved_count"] or 0),
        "total": int(row["total_count"] or 0),
    }


def get_observed_incident_duration_seconds(
    incident: dict[str, object],
    now: datetime | None = None,
) -> int:
    """Return observed incident duration in seconds.

    Note: Because checks are sampled periodically (every 30m), this represents
    observed duration between first observed failure and recovery (or now),
    not exact sub-minute outage duration.
    """
    stored = incident.get("duration_seconds")
    if stored is not None:
        return int(stored)
    started_raw = str(incident["started_at"])
    if started_raw.endswith("Z"):
        started_raw = started_raw[:-1] + "+00:00"
    started_dt = datetime.fromisoformat(started_raw)
    if started_dt.tzinfo is None:
        started_dt = started_dt.replace(tzinfo=UTC)
    ref_now = now if now is not None else datetime.now(UTC)
    return max(0, int((ref_now - started_dt).total_seconds()))
