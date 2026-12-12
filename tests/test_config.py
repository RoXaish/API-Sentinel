"""Tests for YAML endpoint configuration loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from api_sentinel.config import ConfigError, load_config


def _write_yaml(tmp_path: Path, content: str) -> Path:
    cfg = tmp_path / "endpoints.yaml"
    cfg.write_text(content, encoding="utf-8")
    return cfg


def test_load_valid_config(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
settings:
  check_interval_minutes: 30
  retention_days: 90
  stale_threshold_minutes: 75

endpoints:
  - id: github-api
    name: "GitHub API"
    description: "GitHub REST root"
    url: "https://api.github.com/"
    method: GET
    expected_statuses: [200, 204]
    timeout_seconds: 15
    failure_threshold: 2
    enabled: true
  - id: vellelog-disabled
    name: "VelleLog"
    url: "https://example.onrender.com/health"
    enabled: false
""",
    )
    config = load_config(cfg_path)
    assert config.settings.retention_days == 90
    assert len(config.endpoints) == 2
    assert config.endpoints[0].expected_statuses == (200, 204)
    assert config.endpoints[1].enabled is False


def test_reject_duplicate_endpoint_ids(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
endpoints:
  - id: dup-api
    name: "API 1"
    url: "https://api.github.com/"
  - id: dup-api
    name: "API 2"
    url: "https://jsonplaceholder.typicode.com/posts/1"
""",
    )
    with pytest.raises(ConfigError, match="Duplicate endpoint id"):
        load_config(cfg_path)


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "https://user:pass@api.github.com/",
        "https://localhost/health",
        "http://127.0.0.1:8000/health",
        "http://10.0.0.5/health",
        "http://192.168.1.10/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/health",
        "http://[::ffff:127.0.0.1]/health",
        "http://2130706433/health",
        "http://0x7f000001/health",
        "http://0177.0.0.1/health",
        "not-a-url",
    ],
)
def test_reject_invalid_or_unsafe_urls(tmp_path: Path, bad_url: str) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        f"""
endpoints:
  - id: bad-ep
    name: "Bad Endpoint"
    url: "{bad_url}"
""",
    )
    with pytest.raises(ConfigError):
        load_config(cfg_path)


def test_reject_invalid_retention_and_timeout(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
settings:
  retention_days: 7
endpoints:
  - id: ok-ep
    name: "OK"
    url: "https://api.github.com/"
""",
    )
    with pytest.raises(ConfigError, match="retention_days"):
        load_config(cfg_path)

    cfg_path2 = _write_yaml(
        tmp_path,
        """
endpoints:
  - id: bad-timeout
    name: "Bad Timeout"
    url: "https://api.github.com/"
    timeout_seconds: 999
""",
    )
    with pytest.raises(ConfigError, match="timeout_seconds"):
        load_config(cfg_path2)
