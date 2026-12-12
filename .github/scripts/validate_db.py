"""Validate a SQLite snapshot before the monitor workflow uses or publishes it."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

SQLITE_MAGIC = b"SQLite format 3\x00"
REQUIRED_TABLES = {
    "endpoints",
    "monitor_runs",
    "check_results",
    "incidents",
    "endpoint_state",
    "notification_outbox",
}


def validate(db_path: Path) -> None:
    if not db_path.is_file() or db_path.stat().st_size < 100:
        raise SystemExit(f"Database file is missing or empty: {db_path}")
    with db_path.open("rb") as handle:
        if handle.read(16) != SQLITE_MAGIC:
            raise SystemExit(f"Not a SQLite 3 database: {db_path}")

    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA integrity_check;").fetchone()
        if row is None or row[0] != "ok":
            raise SystemExit("SQLite integrity_check failed.")
        tables = {
            name
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = REQUIRED_TABLES - tables
        if missing:
            raise SystemExit(f"Database is missing tables: {', '.join(sorted(missing))}")
    except sqlite3.DatabaseError as exc:
        raise SystemExit(f"Unreadable SQLite database: {exc}") from exc
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: validate_db.py <path-to-sentinel.db>")
    validate(Path(sys.argv[1]))
    print("Snapshot validation passed.")
