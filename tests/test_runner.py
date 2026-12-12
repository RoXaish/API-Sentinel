"""Integration tests for the monitoring CLI and repeated execution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from api_sentinel.db import get_connection
from api_sentinel.runner import main, run_monitoring_cycle


def _write_test_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "endpoints.yaml"
    cfg.write_text(
        """
settings:
  check_interval_minutes: 30
  retention_days: 90
  stale_threshold_minutes: 75

endpoints:
  - id: ep-up
    name: "Healthy Service"
    url: "https://api.github.com/"
    expected_statuses: [200]
    timeout_seconds: 10
    enabled: true
  - id: ep-down
    name: "Unhealthy Service"
    url: "https://jsonplaceholder.typicode.com/posts/1"
    expected_statuses: [200]
    timeout_seconds: 10
    enabled: true
  - id: ep-disabled
    name: "Disabled Service"
    url: "https://example.com/disabled"
    enabled: false
""",
        encoding="utf-8",
    )
    return cfg


def test_repeated_runs_append_history_and_unhealthy_endpoint_does_not_fail_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = _write_test_config(tmp_path)
    db_path = tmp_path / "sentinel.db"

    def fake_request(self, method, url, **kwargs):
        resp = MagicMock()
        resp.status_code = 200 if "github.com" in url else 503
        return resp

    monkeypatch.setattr(requests.Session, "request", fake_request)

    exit1 = main(["--config", str(cfg_path), "--db", str(db_path), "--run-id", "run-1"])
    exit2 = main(["--config", str(cfg_path), "--db", str(db_path), "--run-id", "run-2"])
    # Duplicate run_id should exit cleanly without duplicating rows
    exit_dup = main(["--config", str(cfg_path), "--db", str(db_path), "--run-id", "run-2"])

    assert exit1 == 0
    assert exit2 == 0
    assert exit_dup == 0

    conn = get_connection(db_path, read_only=True)
    try:
        runs = conn.execute("SELECT status, endpoints_checked FROM monitor_runs ORDER BY id").fetchall()
        assert len(runs) == 2
        assert all(r["status"] == "SUCCESS" for r in runs)
        assert all(r["endpoints_checked"] == 2 for r in runs)

        checks_count = conn.execute("SELECT COUNT(*) AS c FROM check_results").fetchone()["c"]
        assert checks_count == 4
    finally:
        conn.close()


def test_init_db_cli_command(tmp_path: Path) -> None:
    db_path = tmp_path / "init_only.db"
    exit_code = main(["--init-db", "--db", str(db_path)])
    assert exit_code == 0
    assert db_path.is_file()


def test_run_monitoring_cycle_missing_config_raises(tmp_path: Path) -> None:
    exit_code = main(["--config", str(tmp_path / "missing.yaml"), "--db", str(tmp_path / "x.db")])
    assert exit_code == 2
