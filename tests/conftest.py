"""Shared pytest fixtures for API Sentinel."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from api_sentinel.config import EndpointConfig
from api_sentinel.db import get_connection, init_db


@pytest.fixture()
def tmp_db_path(tmp_path: Path) -> Path:
    """Return a temporary SQLite database path."""
    return tmp_path / "test_sentinel.db"


@pytest.fixture()
def db_conn(tmp_db_path: Path) -> sqlite3.Connection:
    """Return an initialized SQLite connection and close it after the test."""
    conn = get_connection(tmp_db_path)
    init_db(conn)
    yield conn
    conn.close()


@pytest.fixture()
def sample_endpoint() -> EndpointConfig:
    """Return a valid public endpoint configuration for unit tests."""
    return EndpointConfig(
        id="github-api",
        name="GitHub API",
        description="Baseline public API",
        url="https://api.github.com/",
        method="GET",
        expected_statuses=(200,),
        timeout_seconds=10,
        failure_threshold=2,
        enabled=True,
    )
