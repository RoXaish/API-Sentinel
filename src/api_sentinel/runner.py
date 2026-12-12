"""CLI entrypoint and orchestration for API Sentinel monitoring and notifications."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from api_sentinel import configure_logging
from api_sentinel.checker import check_endpoints, utc_now_iso
from api_sentinel.config import ConfigError, load_config
from api_sentinel.db import (
    DuplicateRunError,
    create_monitor_run,
    finalize_monitor_run,
    get_connection,
    init_db,
    insert_check_results,
    prune_old_records,
    reconcile_stale_runs,
    sync_endpoints,
    transaction,
)
from api_sentinel.notifier import DispatchSummary, dispatch_pending_notifications
from api_sentinel.state_machine import StateTransition, apply_check_transition

logger = logging.getLogger("api_sentinel.runner")

DEFAULT_CONFIG_PATH = Path("config/endpoints.yaml")
DEFAULT_DB_PATH = Path("data/sentinel.db")


def run_monitoring_cycle(
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    db_path: Path | str = DEFAULT_DB_PATH,
    *,
    trigger_source: str = "local",
    run_key: str | None = None,
) -> dict[str, object]:
    """Execute one monitoring cycle and atomically persist checks, state, and incidents.

    Unhealthy endpoints do NOT mark the monitoring run itself as FAILED;
    only unexpected runner/database errors do. Notification delivery is kept
    logically separate from check persistence.
    """
    config = load_config(config_path)
    started_at = utc_now_iso()
    endpoint_map = {ep.id: ep for ep in config.endpoints}

    conn = get_connection(db_path)
    run_id: int | None = None
    try:
        init_db(conn)
        sync_endpoints(conn, config.endpoints, started_at)
        reconcile_stale_runs(conn, now_iso=started_at)
        run_id = create_monitor_run(
            conn,
            trigger_source=trigger_source,
            started_at=started_at,
            run_key=run_key,
        )

        results = check_endpoints(config.endpoints)

        transitions: list[StateTransition] = []
        with transaction(conn):
            insert_check_results(conn, run_id, results)
            for res in results:
                transition = apply_check_transition(
                    conn,
                    endpoint_map[res.endpoint_id],
                    res,
                    stale_threshold_minutes=config.settings.stale_threshold_minutes,
                )
                transitions.append(transition)

        prune_summary = prune_old_records(
            conn,
            retention_days=config.settings.retention_days,
        )

        finished_at = utc_now_iso()
        finalize_monitor_run(
            conn,
            run_id=run_id,
            finished_at=finished_at,
            status="SUCCESS",
            endpoints_checked=len(results),
        )

        up_count = sum(1 for r in results if r.is_up)
        down_count = len(results) - up_count
        skipped_count = len(config.endpoints) - len(results)
        events_queued = sum(1 for t in transitions if t.event_type is not None)

        return {
            "run_id": run_id,
            "status": "SUCCESS",
            "endpoints_checked": len(results),
            "endpoints_up": up_count,
            "endpoints_unhealthy": down_count,
            "endpoints_skipped": skipped_count,
            "events_queued": events_queued,
            "deleted_checks": prune_summary["deleted_checks"],
            "deleted_runs": prune_summary["deleted_runs"],
            "results": results,
            "transitions": transitions,
        }
    except DuplicateRunError:
        raise
    except Exception as exc:
        if run_id is not None:
            try:
                finalize_monitor_run(
                    conn,
                    run_id=run_id,
                    finished_at=utc_now_iso(),
                    status="FAILED",
                    endpoints_checked=0,
                    notes=type(exc).__name__,
                )
            except Exception:
                logger.exception("Failed to mark monitor run %s as FAILED.", run_id)
        raise
    finally:
        conn.close()


def run_notification_dispatch(
    db_path: Path | str = DEFAULT_DB_PATH,
    *,
    dry_run: bool = False,
) -> DispatchSummary:
    """Process pending notification_outbox events from SQLite."""
    conn = get_connection(db_path)
    try:
        init_db(conn)
        return dispatch_pending_notifications(conn, dry_run=dry_run)
    finally:
        conn.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="api-sentinel",
        description="API Sentinel — Automated HTTP API health monitor",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.getenv("API_SENTINEL_CONFIG", str(DEFAULT_CONFIG_PATH))),
        help="Path to endpoints YAML configuration file.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.getenv("API_SENTINEL_DB", str(DEFAULT_DB_PATH))),
        help="Path to SQLite database file.",
    )
    parser.add_argument(
        "--init-db",
        action="store_true",
        help="Initialize the SQLite database schema and exit.",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Dispatch pending notification_outbox events after monitoring.",
    )
    parser.add_argument(
        "--notify-only",
        action="store_true",
        help="Only process pending notification_outbox events without running checks.",
    )
    parser.add_argument(
        "--dry-run-notify",
        action="store_true",
        help="Preview pending Discord notification payloads without sending or modifying outbox state.",
    )
    parser.add_argument(
        "--trigger-source",
        choices=("local", "schedule", "workflow_dispatch"),
        default="local",
        help="Origin of this monitoring execution.",
    )
    parser.add_argument(
        "--run-id",
        dest="run_key",
        default=None,
        help="Optional unique run identifier to prevent duplicate run recording.",
    )
    parser.add_argument(
        "--log-level",
        default=os.getenv("API_SENTINEL_LOG_LEVEL", "INFO"),
        help="Logging level (DEBUG, INFO, WARNING, ERROR).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)

    if args.init_db:
        conn = get_connection(args.db)
        try:
            init_db(conn)
        finally:
            conn.close()
        print(f"Initialized SQLite database at {args.db}")
        return 0

    if not args.notify_only and not (args.dry_run_notify and not args.notify):
        try:
            summary = run_monitoring_cycle(
                config_path=args.config,
                db_path=args.db,
                trigger_source=args.trigger_source,
                run_key=args.run_key,
            )
        except ConfigError as exc:
            logger.error("Configuration error: %s", exc)
            return 2
        except DuplicateRunError as exc:
            logger.warning("Duplicate run skipped: %s", exc)
            return 0
        except Exception as exc:
            logger.exception("Monitoring execution failed: %s", type(exc).__name__)
            return 1

        print(
            f"Run #{summary['run_id']} ({summary['status']}): "
            f"{summary['endpoints_checked']} checked "
            f"({summary['endpoints_up']} up, {summary['endpoints_unhealthy']} unhealthy, "
            f"{summary['endpoints_skipped']} skipped, "
            f"{summary['events_queued']} alert event(s) queued)"
        )

    if args.notify or args.notify_only or args.dry_run_notify:
        dispatch = run_notification_dispatch(args.db, dry_run=args.dry_run_notify)
        if args.dry_run_notify:
            print(f"Dry-run notifications: {dispatch.pending_found} pending event(s)")
            for idx, preview in enumerate(dispatch.previews, start=1):
                print(f"--- Preview #{idx} ---")
                print(json.dumps(preview, indent=2))
        else:
            print(
                f"Notifications: {dispatch.pending_found} pending, "
                f"{dispatch.sent} sent, {dispatch.deferred} deferred, {dispatch.failed} failed"
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
