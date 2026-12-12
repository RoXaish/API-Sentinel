"""Tests for dashboard data-access, charts, XSS escaping, demo isolation, and Streamlit AppTest."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from streamlit.testing.v1 import AppTest

from api_sentinel.db import get_connection
from api_sentinel.metrics import (
    EndpointMetrics,
    compute_sample_coverage,
    expected_checks_for_window,
)
from dashboard.charts import build_latency_comparison_chart, insert_gap_breaks
from dashboard.components import (
    compute_aggregate_overview_kpis,
    esc,
    render_incident_card_html,
    resolve_global_banner_state,
)
from dashboard.data_access import (
    MAX_SNAPSHOT_BYTES,
    SnapshotValidationError,
    download_remote_snapshot_bytes,
    get_dashboard_snapshot,
    load_remote_snapshot,
    read_snapshot_from_db,
    sanitize_display_url,
)
from dashboard.demo_data import REAL_DB_PATH, generate_demo_database


def test_demo_generator_refuses_real_db_path() -> None:
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        generate_demo_database(REAL_DB_PATH)


def test_sample_coverage_math() -> None:
    assert expected_checks_for_window("24h") == 48
    assert expected_checks_for_window("7d") == 336
    assert expected_checks_for_window("30d") == 1440
    assert compute_sample_coverage("24h", 0) == 0.0
    assert compute_sample_coverage("24h", 24) == 50.0
    assert compute_sample_coverage("24h", 48) == 100.0
    assert compute_sample_coverage("24h", 96) == 100.0
    assert compute_sample_coverage("30d", 720) == 50.0


def test_local_and_demo_read_only_loading(tmp_path: Path) -> None:
    demo_db = tmp_path / "demo.db"
    generate_demo_database(demo_db, stale=False)

    snap = read_snapshot_from_db(
        demo_db,
        mode="demo",
        is_demo=True,
        source_label="Demo",
    )
    assert snap.is_demo is True
    assert snap.db_missing is False
    assert snap.is_stale is False
    assert len(snap.endpoints) == 5
    assert snap.incident_counts["open"] == 1
    assert snap.incident_counts["resolved"] == 2


def test_stale_demo_detection(tmp_path: Path) -> None:
    stale_db = tmp_path / "stale_demo.db"
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    generate_demo_database(stale_db, stale=True, now=now)

    snap = read_snapshot_from_db(
        stale_db,
        mode="demo",
        is_demo=True,
        source_label="Demo",
        now=now,
    )
    assert snap.is_stale is True
    assert snap.stale_minutes is not None and snap.stale_minutes > 75
    _, _, title, _ = resolve_global_banner_state(snap)
    assert title == "Monitoring Data Stale"


def test_remote_snapshot_download_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    demo_db = tmp_path / "valid.db"
    generate_demo_database(demo_db)
    valid_bytes = demo_db.read_bytes()

    mock_resp = MagicMock()
    mock_resp.headers = {"Content-Length": str(len(valid_bytes))}
    mock_resp.iter_content.return_value = [valid_bytes]
    mock_resp.raise_for_status.return_value = None
    mock_resp.close.return_value = None
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: mock_resp)

    snap = load_remote_snapshot("https://raw.githubusercontent.com/user/repo/data/sentinel.db")
    assert snap.mode == "remote"
    assert snap.db_missing is False
    assert len(snap.endpoints) == 5


def test_invalid_snapshot_bytes_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_resp = MagicMock()
    mock_resp.headers = {}
    mock_resp.iter_content.return_value = [b"not-a-sqlite-file"]
    mock_resp.raise_for_status.return_value = None
    mock_resp.close.return_value = None
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: mock_resp)

    with pytest.raises(SnapshotValidationError):
        load_remote_snapshot("https://raw.githubusercontent.com/user/repo/data/sentinel.db")


def test_remote_snapshot_requires_https(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    def fail_get(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("requests.get must not be called for non-HTTPS URLs")

    monkeypatch.setattr(requests, "get", fail_get)
    with pytest.raises(SnapshotValidationError, match="https"):
        load_remote_snapshot("http://raw.githubusercontent.com/user/repo/data/sentinel.db")
    assert called is False


def test_remote_snapshot_rejects_declared_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_resp = MagicMock()
    mock_resp.headers = {"Content-Length": str(MAX_SNAPSHOT_BYTES + 1)}
    mock_resp.raise_for_status.return_value = None
    mock_resp.close.return_value = None
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: mock_resp)

    with pytest.raises(SnapshotValidationError, match="too large"):
        download_remote_snapshot_bytes("https://example.com/sentinel.db")


def test_remote_snapshot_rejects_chunked_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_resp = MagicMock()
    mock_resp.headers = {}
    mock_resp.iter_content.return_value = [b"x" * 11, b"y" * 11]
    mock_resp.raise_for_status.return_value = None
    mock_resp.close.return_value = None
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: mock_resp)

    with pytest.raises(SnapshotValidationError, match="exceeds"):
        download_remote_snapshot_bytes("https://example.com/sentinel.db", max_bytes=20)


def test_remote_failure_never_falls_back_to_demo_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.invalid/phase06-unique-snapshot.db"

    def fail_get(*args, **kwargs):
        raise requests.exceptions.ConnectionError("simulated network failure")

    monkeypatch.setattr(requests, "get", fail_get)
    snap = get_dashboard_snapshot(mode="remote", remote_url=url)
    assert snap.db_missing is True
    assert snap.is_demo is False
    assert snap.endpoints == ()
    assert snap.fetch_error is not None


def test_missing_local_db_returns_graceful_empty_snapshot(tmp_path: Path) -> None:
    snap = get_dashboard_snapshot(mode="local", local_db_path=tmp_path / "does_not_exist.db")
    assert snap.db_missing is True
    _, _, title, _ = resolve_global_banner_state(snap)
    assert title == "Awaiting Monitoring Data"


def test_aggregate_kpis_exclude_missing_and_empty_windows() -> None:
    eps = [
        {"id": "ep1", "current_status": "UP", "enabled": 1},
        {"id": "ep2", "current_status": "DOWN", "enabled": 1},
    ]
    metrics_map = {
        "ep1": EndpointMetrics("ep1", "24h", 4, 4, 0, 100.0, 100.0, 100.0, 100.0, True),
        "ep2": EndpointMetrics("ep2", "24h", 4, 2, 2, 50.0, 200.0, 200.0, 200.0, True),
    }
    kpis = compute_aggregate_overview_kpis(eps, metrics_map, open_incidents_count=1, window="24h")
    assert kpis[0]["value"] == "1 / 2"
    assert kpis[1]["value"] == "75.00%"
    assert kpis[3]["value"] == "1"

    empty_kpis = compute_aggregate_overview_kpis(
        eps,
        {"ep1": EndpointMetrics("ep1", "24h", 0, 0, 0, None, None, None, None, False)},
        open_incidents_count=0,
        window="24h",
    )
    assert empty_kpis[1]["value"] == "N/A"
    assert empty_kpis[2]["value"] == "N/A"


def test_missing_interval_inserts_gap_break_and_connectgaps_false() -> None:
    checks = [
        {"checked_at": "2026-12-12T00:00:00Z", "is_up": 1, "status_code": 200, "response_time_ms": 50.0},
        # 3-hour gap (> 75m)
        {"checked_at": "2026-12-12T03:00:00Z", "is_up": 1, "status_code": 200, "response_time_ms": 60.0},
    ]
    xs, ys, _ = insert_gap_breaks(checks)
    assert len(xs) == 3
    assert ys[1] is None

    fig = build_latency_comparison_chart(
        [{"id": "ep1", "name": "Svc"}],
        {"ep1": checks},
        window="24h",
        now=datetime(2026, 12, 12, 4, 0, 0, tzinfo=UTC),
    )
    assert fig is not None
    assert fig.data[0].connectgaps is False


def test_html_escaping_and_url_sanitization() -> None:
    assert sanitize_display_url("https://api.example.com/health?token=secret123#frag") == "https://api.example.com/health"
    assert sanitize_display_url("https://user:pass@api.example.com:8443/health") == "https://api.example.com:8443/health"
    assert "<script>" not in esc("<script>alert(1)</script>")

    rendered = render_incident_card_html(
        {
            "id": 1,
            "status": "OPEN",
            "started_at": "2026-12-12T01:00:00Z",
            "confirmed_at": "2026-12-12T01:30:00Z",
            "resolved_at": None,
            "last_status_code": 500,
            "last_error_summary": "<img src=x onerror=alert(1)>",
        },
        "<script>bad</script>",
    )
    assert "<script>" not in rendered
    assert "<img" not in rendered
    assert "&lt;script&gt;bad&lt;/script&gt;" in rendered


def test_dashboard_opens_database_read_only(tmp_path: Path) -> None:
    demo_db = tmp_path / "ro_demo.db"
    generate_demo_database(demo_db)

    conn = get_connection(demo_db, read_only=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO endpoints (id, name, url, expected_statuses, timeout_seconds, updated_at) "
                "VALUES ('x', 'x', 'https://example.com/', '[200]', 10, '2026-12-12T00:00:00Z')"
            )
    finally:
        conn.close()


def test_streamlit_apptest_navigation_across_all_three_views(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    demo_db = tmp_path / "apptest_demo.db"
    generate_demo_database(demo_db)

    monkeypatch.setenv("API_SENTINEL_DASHBOARD_MODE", "demo")
    monkeypatch.setenv("API_SENTINEL_DEMO_DB", str(demo_db))

    app_path = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")
    at = AppTest.from_file(app_path, default_timeout=20)
    at.run()
    assert not at.exception

    # Switch to Service Details
    at.radio(key="active_view").set_value("Service Details").run()
    assert not at.exception

    # Switch to Incident History
    at.radio(key="active_view").set_value("Incident History").run()
    assert not at.exception

    # Jump from Overview to the selected service via the button callback
    at.radio(key="active_view").set_value("Overview").run()
    assert not at.exception
    chosen = at.selectbox(key="overview_service_jump").value
    jump = next(b for b in at.button if "View Service Details" in b.label)
    jump.click().run()
    assert not at.exception
    assert at.radio(key="active_view").value == "Service Details"
    assert at.selectbox(key="service_details_selector").value == chosen
