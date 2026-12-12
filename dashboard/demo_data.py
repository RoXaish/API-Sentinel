"""Deterministic synthetic demo-data generator for local UI evaluation.

Generates a standalone SQLite database at data/demo_sentinel.db (separate from
data/sentinel.db) containing realistic services, variable latencies, missing
intervals, degraded state, and open/resolved incidents. Never triggers alerts
or overwrites real monitoring history.
"""

from __future__ import annotations

import argparse
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import (
    create_monitor_run,
    finalize_monitor_run,
    get_connection,
    init_db,
    insert_check_results,
    sync_endpoints,
    transaction,
)
from api_sentinel.state_machine import apply_check_transition

DEFAULT_DEMO_DB = Path("data/demo_sentinel.db")
REAL_DB_PATH = Path("data/sentinel.db")


def generate_demo_database(
    output_path: Path | str = DEFAULT_DEMO_DB,
    *,
    stale: bool = False,
    now: datetime | None = None,
) -> Path:
    """Create or overwrite a deterministic demo SQLite database."""
    target = Path(output_path)
    if target.resolve() == REAL_DB_PATH.resolve():
        raise ValueError("Refusing to overwrite the real monitoring database (data/sentinel.db).")

    if target.exists():
        target.unlink()

    rng = random.Random(42)
    ref_now = (now or datetime.now(UTC)).replace(second=0, microsecond=0)
    if stale:
        ref_now = ref_now - timedelta(minutes=110)

    endpoints = (
        EndpointConfig(
            id="vellelog-backend",
            name="VelleLog Backend API",
            description="Portfolio journal API hosted on Render (cold-start tolerant)",
            url="https://vellelog-demo.onrender.com/health",
            expected_statuses=(200,),
            timeout_seconds=50,
            failure_threshold=2,
            enabled=True,
        ),
        EndpointConfig(
            id="github-api-root",
            name="GitHub Public API",
            description="GitHub REST API baseline availability target",
            url="https://api.github.com/",
            expected_statuses=(200,),
            timeout_seconds=10,
            failure_threshold=2,
            enabled=True,
        ),
        EndpointConfig(
            id="payments-gateway",
            name="Payments Webhook Service",
            description="Public payment callback verification endpoint",
            url="https://payments-demo.example.com/health",
            expected_statuses=(200,),
            timeout_seconds=15,
            failure_threshold=2,
            enabled=True,
        ),
        EndpointConfig(
            id="analytics-ingest",
            name="Analytics Ingest API",
            description="Telemetry ingestion edge endpoint",
            url="https://ingest-demo.example.com/v1/health",
            expected_statuses=(200,),
            timeout_seconds=15,
            failure_threshold=2,
            enabled=True,
        ),
        EndpointConfig(
            id="legacy-billing",
            name="Legacy Billing v1",
            description="Deprecated endpoint retained for historical reference",
            url="https://legacy-demo.example.com/health",
            expected_statuses=(200,),
            timeout_seconds=10,
            failure_threshold=2,
            enabled=False,
        ),
    )
    ep_map = {ep.id: ep for ep in endpoints}

    conn = get_connection(target)
    try:
        conn.execute("PRAGMA journal_mode = MEMORY;")
        conn.execute("PRAGMA synchronous = OFF;")
        init_db(conn)
        start_time = ref_now - timedelta(days=30)
        sync_endpoints(conn, endpoints, start_time.strftime("%Y-%m-%dT%H:%M:%SZ"))

        total_ticks = 30 * 48  # 30 days at 30-minute intervals
        for tick in range(total_ticks + 1):
            tick_dt = start_time + timedelta(minutes=30 * tick)
            tick_iso = tick_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

            # Introduce a 4-hour missing-monitoring gap 2 days ago (ticks from -96 to -89)
            ticks_from_end = total_ticks - tick
            if 89 <= ticks_from_end <= 96:
                continue

            run_id = create_monitor_run(
                conn,
                trigger_source="schedule",
                started_at=tick_iso,
                run_key=f"demo-tick-{tick}",
            )

            results: list[CheckResult] = []
            for ep in endpoints:
                if not ep.enabled:
                    continue

                is_up = True
                status_code: int | None = 200
                err_type: str | None = None
                err_msg: str | None = None

                if ep.id == "vellelog-backend":
                    # Resolved incident 5 days ago (3 consecutive failures = 90m observed)
                    if 240 <= ticks_from_end <= 242:
                        is_up = False
                        status_code = 502
                        err_type = "UnexpectedStatus"
                        err_msg = "HTTP 502 (expected 200)"
                        latency = round(rng.uniform(420.0, 980.0), 2)
                    else:
                        # Occasional cold-start spikes
                        latency = (
                            round(rng.uniform(620.0, 1450.0), 2)
                            if tick % 11 == 0
                            else round(rng.uniform(160.0, 340.0), 2)
                        )
                elif ep.id == "github-api-root":
                    latency = round(rng.uniform(42.0, 125.0), 2)
                elif ep.id == "payments-gateway":
                    # Single recent failure -> DEGRADED at latest tick
                    if ticks_from_end == 0:
                        is_up = False
                        status_code = None
                        err_type = "Timeout"
                        err_msg = "Request timed out after 15s"
                        latency = 15002.4
                    else:
                        latency = round(rng.uniform(110.0, 260.0), 2)
                elif ep.id == "analytics-ingest":
                    # Active OPEN incident for last 3 checks -> DOWN
                    if ticks_from_end in (0, 1, 2):
                        is_up = False
                        status_code = 503
                        err_type = "UnexpectedStatus"
                        err_msg = "HTTP 503 (expected 200)"
                        latency = round(rng.uniform(180.0, 410.0), 2)
                    # Earlier resolved incident 12 days ago
                    elif 575 <= ticks_from_end <= 577:
                        is_up = False
                        status_code = 500
                        err_type = "UnexpectedStatus"
                        err_msg = "HTTP 500 (expected 200)"
                        latency = round(rng.uniform(210.0, 390.0), 2)
                    else:
                        latency = round(rng.uniform(75.0, 195.0), 2)
                else:
                    latency = 100.0

                results.append(
                    CheckResult(
                        endpoint_id=ep.id,
                        checked_at=tick_iso,
                        status_code=status_code,
                        response_time_ms=latency,
                        is_up=is_up,
                        error_type=err_type,
                        error_message=err_msg,
                    )
                )

            with transaction(conn):
                insert_check_results(conn, run_id, results)
                for res in results:
                    apply_check_transition(conn, ep_map[res.endpoint_id], res)

            finalize_monitor_run(
                conn,
                run_id=run_id,
                finished_at=tick_iso,
                status="SUCCESS",
                endpoints_checked=len(results),
            )
    finally:
        conn.close()

    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic demo DB for API Sentinel UI.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_DEMO_DB,
        help="Destination demo SQLite path (default: data/demo_sentinel.db).",
    )
    parser.add_argument(
        "--stale",
        action="store_true",
        help="Shift demo timestamps back >75 minutes to preview stale-data UI state.",
    )
    args = parser.parse_args()
    out = generate_demo_database(args.output, stale=args.stale)
    print(f"Generated deterministic demo database at {out} (stale={args.stale})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
