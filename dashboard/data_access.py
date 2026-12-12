"""Read-only data-access layer for the API Sentinel Streamlit dashboard.

Supports local SQLite files, deterministic demo databases, and remote GitHub
data-branch snapshots. Never writes, migrates, or modifies monitoring databases,
and never imports runner or notification modules.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
import streamlit as st

from api_sentinel.metrics import (
    EndpointMetrics,
    get_endpoint_metrics,
    get_historical_checks,
    get_incident_counts,
    get_incidents,
    get_last_completed_run,
)

SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"
REQUIRED_TABLES = frozenset(
    {"endpoints", "monitor_runs", "check_results", "incidents", "endpoint_state"}
)
STALE_THRESHOLD_MINUTES = 75
CACHE_TTL_SECONDS = 300
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
DOWNLOAD_CHUNK_BYTES = 256 * 1024

_LAST_GOOD_CACHE: dict[str, DashboardSnapshot] = {}


class SnapshotValidationError(ValueError):
    """Raised when a SQLite snapshot is malformed or incompatible."""


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    """Immutable in-memory snapshot of monitoring telemetry for UI rendering."""

    mode: str  # "local" | "remote" | "demo"
    is_demo: bool
    source_label: str
    fetched_at: datetime
    last_run: dict[str, object] | None
    is_stale: bool
    stale_minutes: float | None
    endpoints: tuple[dict[str, object], ...]
    metrics_by_window: dict[str, dict[str, EndpointMetrics]]
    checks_30d: dict[str, list[dict[str, object]]]
    incidents: tuple[dict[str, object], ...]
    incident_counts: dict[str, int]
    fetch_error: str | None = None
    using_fallback_cache: bool = False
    db_missing: bool = False


def sanitize_display_url(raw_url: str) -> str:
    """Strip query parameters, fragments, and credentials from a URL for safe display."""
    parsed = urlparse(raw_url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or "/"
    if not parsed.scheme or not host:
        return "Configured Public Endpoint"
    return f"{parsed.scheme}://{host}{port}{path}"


def _parse_utc_iso(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _validate_sqlite_file(db_path: Path) -> None:
    if not db_path.is_file() or db_path.stat().st_size < 100:
        raise SnapshotValidationError("Database file is missing or empty.")

    with db_path.open("rb") as handle:
        header = handle.read(16)
    if header != SQLITE_MAGIC_HEADER:
        raise SnapshotValidationError("Snapshot is not a valid SQLite 3 database.")

    conn = _open_readonly(db_path)
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise SnapshotValidationError("SQLite integrity check failed.")

        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = REQUIRED_TABLES - tables
        if missing:
            raise SnapshotValidationError(
                f"Incompatible database schema (missing: {', '.join(sorted(missing))})."
            )
    except sqlite3.DatabaseError as exc:
        raise SnapshotValidationError("Malformed or unreadable SQLite snapshot.") from exc
    finally:
        conn.close()


def read_snapshot_from_db(
    db_path: Path,
    *,
    mode: str,
    is_demo: bool,
    source_label: str,
    now: datetime | None = None,
) -> DashboardSnapshot:
    """Validate and read all dashboard telemetry from a local SQLite file (read-only)."""
    _validate_sqlite_file(db_path)
    ref_now = now if now is not None else datetime.now(UTC)

    conn = _open_readonly(db_path)
    try:
        ep_rows = conn.execute(
            """
            SELECT
                e.id, e.name, e.description, e.url, e.method, e.expected_statuses,
                e.timeout_seconds, e.failure_threshold, e.enabled, e.updated_at,
                COALESCE(es.current_status, 'UNKNOWN') AS current_status,
                COALESCE(es.consecutive_failures, 0) AS consecutive_failures,
                es.first_failure_at,
                es.last_checked_at,
                es.last_status_code,
                es.last_response_time_ms,
                es.active_incident_id
            FROM endpoints e
            LEFT JOIN endpoint_state es ON e.id = es.endpoint_id
            ORDER BY e.enabled DESC, e.name ASC
            """
        ).fetchall()

        endpoints: list[dict[str, object]] = []
        for row in ep_rows:
            item = dict(row)
            item["display_url"] = sanitize_display_url(str(item["url"]))
            endpoints.append(item)

        last_run = get_last_completed_run(conn)
        is_stale = False
        stale_minutes: float | None = None
        if last_run is not None and last_run.get("finished_at"):
            finished_dt = _parse_utc_iso(str(last_run["finished_at"]))
            stale_minutes = max(0.0, (ref_now - finished_dt).total_seconds() / 60.0)
            is_stale = stale_minutes > STALE_THRESHOLD_MINUTES

        metrics_by_window: dict[str, dict[str, EndpointMetrics]] = {
            "24h": {},
            "7d": {},
            "30d": {},
        }
        checks_30d: dict[str, list[dict[str, object]]] = {}

        for ep in endpoints:
            ep_id = str(ep["id"])
            for win in ("24h", "7d", "30d"):
                metrics_by_window[win][ep_id] = get_endpoint_metrics(
                    conn, ep_id, window=win, now=ref_now
                )
            checks_30d[ep_id] = get_historical_checks(conn, ep_id, window="30d", now=ref_now)

        incidents = tuple(get_incidents(conn))
        incident_counts = get_incident_counts(conn)

        return DashboardSnapshot(
            mode=mode,
            is_demo=is_demo,
            source_label=source_label,
            fetched_at=ref_now,
            last_run=last_run,
            is_stale=is_stale,
            stale_minutes=stale_minutes,
            endpoints=tuple(endpoints),
            metrics_by_window=metrics_by_window,
            checks_30d=checks_30d,
            incidents=incidents,
            incident_counts=incident_counts,
        )
    finally:
        conn.close()


def _parse_content_length(value: object) -> int | None:
    try:
        length = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return length if length >= 0 else None


def download_remote_snapshot_bytes(
    snapshot_url: str,
    *,
    timeout_seconds: int = 15,
    max_bytes: int = MAX_SNAPSHOT_BYTES,
) -> bytes:
    """Download remote SQLite snapshot bytes with bounded timeout and size.

    Uses streamed reads so an unexpectedly large (or hostile) response cannot
    exhaust process memory. Only HTTPS snapshot URLs are accepted.
    """
    if not snapshot_url.lower().startswith("https://"):
        raise SnapshotValidationError("Remote snapshot URL must use the https:// scheme.")

    response = requests.get(
        snapshot_url,
        timeout=timeout_seconds,
        headers={"User-Agent": "API-Sentinel-Dashboard/1.0"},
        stream=True,
    )
    try:
        response.raise_for_status()

        declared = _parse_content_length(response.headers.get("Content-Length"))
        if declared is not None and declared > max_bytes:
            raise SnapshotValidationError(
                f"Remote snapshot is too large ({declared} bytes; limit {max_bytes})."
            )

        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise SnapshotValidationError(
                    f"Remote snapshot exceeds the {max_bytes}-byte limit."
                )
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        response.close()


def load_remote_snapshot(
    snapshot_url: str,
    *,
    timeout_seconds: int = 15,
    now: datetime | None = None,
) -> DashboardSnapshot:
    """Download, validate, and read a remote SQLite snapshot using safe temp cleanup."""
    raw_bytes = download_remote_snapshot_bytes(snapshot_url, timeout_seconds=timeout_seconds)
    if not raw_bytes.startswith(SQLITE_MAGIC_HEADER):
        raise SnapshotValidationError("Downloaded remote file is not a valid SQLite database.")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(raw_bytes)

        return read_snapshot_from_db(
            tmp_path,
            mode="remote",
            is_demo=False,
            source_label="GitHub Data Branch Snapshot",
            now=now,
        )
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner=False)
def _cached_load_snapshot(
    mode: str,
    local_path_str: str,
    remote_url: str,
) -> DashboardSnapshot:
    if mode in ("local", "demo"):
        db_path = Path(local_path_str)
        if not db_path.is_file():
            return DashboardSnapshot(
                mode=mode,
                is_demo=(mode == "demo"),
                source_label=str(db_path),
                fetched_at=datetime.now(UTC),
                last_run=None,
                is_stale=False,
                stale_minutes=None,
                endpoints=(),
                metrics_by_window={"24h": {}, "7d": {}, "30d": {}},
                checks_30d={},
                incidents=(),
                incident_counts={"open": 0, "resolved": 0, "total": 0},
                db_missing=True,
            )
        return read_snapshot_from_db(
            db_path,
            mode=mode,
            is_demo=(mode == "demo"),
            source_label="Demo Preview Database" if mode == "demo" else str(db_path),
        )

    return load_remote_snapshot(remote_url)


def get_dashboard_snapshot(
    *,
    mode: str | None = None,
    local_db_path: Path | str | None = None,
    remote_url: str | None = None,
) -> DashboardSnapshot:
    """Resolve data source mode and return a cached DashboardSnapshot with safe fallback."""
    resolved_mode = (mode or os.getenv("API_SENTINEL_DASHBOARD_MODE", "local")).strip().lower()
    if resolved_mode not in ("local", "remote", "demo"):
        resolved_mode = "local"

    if resolved_mode == "demo":
        resolved_local = Path(
            local_db_path or os.getenv("API_SENTINEL_DEMO_DB", "data/demo_sentinel.db")
        )
    else:
        resolved_local = Path(
            local_db_path or os.getenv("API_SENTINEL_DB", "data/sentinel.db")
        )

    resolved_remote = (
        remote_url
        or os.getenv("API_SENTINEL_SNAPSHOT_URL", "")
    ).strip()

    if resolved_mode == "remote" and not resolved_remote:
        return DashboardSnapshot(
            mode="remote",
            is_demo=False,
            source_label="Remote Snapshot (Unconfigured)",
            fetched_at=datetime.now(UTC),
            last_run=None,
            is_stale=False,
            stale_minutes=None,
            endpoints=(),
            metrics_by_window={"24h": {}, "7d": {}, "30d": {}},
            checks_30d={},
            incidents=(),
            incident_counts={"open": 0, "resolved": 0, "total": 0},
            fetch_error="Remote snapshot URL is not configured (set API_SENTINEL_SNAPSHOT_URL).",
            db_missing=True,
        )

    cache_key = f"{resolved_mode}:{resolved_local}:{resolved_remote}"
    try:
        snapshot = _cached_load_snapshot(resolved_mode, str(resolved_local), resolved_remote)
        if not snapshot.db_missing:
            _LAST_GOOD_CACHE[cache_key] = snapshot
        return snapshot
    except (requests.RequestException, SnapshotValidationError, sqlite3.DatabaseError) as exc:
        safe_err = (
            str(exc)
            if isinstance(exc, SnapshotValidationError)
            else "Unable to retrieve or validate the monitoring snapshot."
        )
        fallback = _LAST_GOOD_CACHE.get(cache_key)
        if fallback is not None:
            return DashboardSnapshot(
                mode=fallback.mode,
                is_demo=fallback.is_demo,
                source_label=fallback.source_label,
                fetched_at=fallback.fetched_at,
                last_run=fallback.last_run,
                is_stale=True,
                stale_minutes=fallback.stale_minutes,
                endpoints=fallback.endpoints,
                metrics_by_window=fallback.metrics_by_window,
                checks_30d=fallback.checks_30d,
                incidents=fallback.incidents,
                incident_counts=fallback.incident_counts,
                fetch_error=f"{safe_err} Showing last cached snapshot.",
                using_fallback_cache=True,
                db_missing=False,
            )
        return DashboardSnapshot(
            mode=resolved_mode,
            is_demo=(resolved_mode == "demo"),
            source_label=resolved_remote if resolved_mode == "remote" else str(resolved_local),
            fetched_at=datetime.now(UTC),
            last_run=None,
            is_stale=False,
            stale_minutes=None,
            endpoints=(),
            metrics_by_window={"24h": {}, "7d": {}, "30d": {}},
            checks_30d={},
            incidents=(),
            incident_counts={"open": 0, "resolved": 0, "total": 0},
            fetch_error=safe_err,
            db_missing=True,
        )
