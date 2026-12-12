"""Deterministic endpoint state machine and incident lifecycle management."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from api_sentinel.checker import CheckResult
from api_sentinel.config import EndpointConfig
from api_sentinel.db import enqueue_notification_event

logger = logging.getLogger("api_sentinel.state_machine")


@dataclass(frozen=True, slots=True)
class StateTransition:
    """Outcome of applying a single check result to an endpoint's state."""

    endpoint_id: str
    previous_status: str
    new_status: str
    applied: bool
    incident_id: int | None = None
    event_type: str | None = None
    reason: str | None = None


def parse_utc_iso(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp (with Z suffix) into a timezone-aware datetime."""
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def format_error_summary(check: CheckResult) -> str:
    """Build a concise, sanitized failure reason from a CheckResult."""
    if check.error_type and check.error_message:
        return f"{check.error_type}: {check.error_message}"
    if check.error_message:
        return check.error_message
    if check.status_code is not None:
        return f"HTTP {check.status_code}"
    return "Unknown failure"


def apply_check_transition(
    conn: sqlite3.Connection,
    endpoint: EndpointConfig,
    check: CheckResult,
    *,
    stale_threshold_minutes: int = 75,
) -> StateTransition:
    """Apply a check result to endpoint_state, incidents, and notification_outbox.

    Must be called inside an active database transaction so all updates commit
    or roll back atomically.
    """
    state_row = conn.execute(
        """
        SELECT current_status, consecutive_failures, first_failure_at,
               last_checked_at, active_incident_id
        FROM endpoint_state
        WHERE endpoint_id = ?
        """,
        (endpoint.id,),
    ).fetchone()

    if state_row is None:
        raise ValueError(f"Missing endpoint_state row for '{endpoint.id}'.")

    prev_status: str = state_row["current_status"]
    consecutive_failures: int = int(state_row["consecutive_failures"])
    first_failure_at: str | None = state_row["first_failure_at"]
    last_checked_at: str | None = state_row["last_checked_at"]
    active_incident_id: int | None = state_row["active_incident_id"]

    check_dt = parse_utc_iso(check.checked_at)

    # Guard: duplicate or historical out-of-order check must not overwrite newer state
    if last_checked_at is not None:
        last_dt = parse_utc_iso(last_checked_at)
        if check_dt <= last_dt:
            reason = "duplicate_timestamp" if check_dt == last_dt else "out_of_order"
            logger.warning(
                "Skipping %s check for %s (checked_at=%s <= last_checked_at=%s)",
                reason,
                endpoint.id,
                check.checked_at,
                last_checked_at,
            )
            return StateTransition(
                endpoint_id=endpoint.id,
                previous_status=prev_status,
                new_status=prev_status,
                applied=False,
                incident_id=active_incident_id,
                reason=reason,
            )

        gap_minutes = (check_dt - last_dt).total_seconds() / 60.0
        if gap_minutes > stale_threshold_minutes and prev_status == "DEGRADED":
            # Reset unconfirmed consecutive failure streak across large monitoring gaps.
            # Existing OPEN incidents (DOWN) are intentionally NOT auto-resolved.
            consecutive_failures = 0
            first_failure_at = None

    if check.is_up:
        event_type: str | None = None
        resolved_incident_id: int | None = None

        if prev_status == "DOWN":
            incident_row = _get_open_incident(conn, endpoint.id, active_incident_id)
            if incident_row is not None:
                resolved_incident_id = int(incident_row["id"])
                started_dt = parse_utc_iso(incident_row["started_at"])
                observed_duration = max(0, int((check_dt - started_dt).total_seconds()))

                conn.execute(
                    """
                    UPDATE incidents
                    SET status = 'RESOLVED',
                        resolved_at = ?,
                        duration_seconds = ?
                    WHERE id = ?
                    """,
                    (check.checked_at, observed_duration, resolved_incident_id),
                )

                enqueue_notification_event(
                    conn,
                    incident_id=resolved_incident_id,
                    endpoint_id=endpoint.id,
                    event_type="RECOVERY",
                    created_at=check.checked_at,
                    payload={
                        "service_name": endpoint.name,
                        "endpoint_id": endpoint.id,
                        "incident_id": resolved_incident_id,
                        "status": "RECOVERED",
                        "status_code": check.status_code,
                        "response_time_ms": check.response_time_ms,
                        "observed_duration_seconds": observed_duration,
                        "recovered_at": check.checked_at,
                    },
                )
                event_type = "RECOVERY"

        conn.execute(
            """
            UPDATE endpoint_state
            SET current_status = 'UP',
                consecutive_failures = 0,
                first_failure_at = NULL,
                last_checked_at = ?,
                last_status_code = ?,
                last_response_time_ms = ?,
                active_incident_id = NULL,
                updated_at = ?
            WHERE endpoint_id = ?
            """,
            (
                check.checked_at,
                check.status_code,
                check.response_time_ms,
                check.checked_at,
                endpoint.id,
            ),
        )

        return StateTransition(
            endpoint_id=endpoint.id,
            previous_status=prev_status,
            new_status="UP",
            applied=True,
            incident_id=resolved_incident_id,
            event_type=event_type,
        )

    # Unsuccessful check
    new_failures = consecutive_failures + 1
    effective_first_failure = first_failure_at or check.checked_at
    error_summary = format_error_summary(check)

    if prev_status == "DOWN":
        open_incident = _get_open_incident(conn, endpoint.id, active_incident_id)
        if open_incident is not None:
            incident_id = int(open_incident["id"])
            conn.execute(
                """
                UPDATE incidents
                SET failure_count = failure_count + 1,
                    last_status_code = ?,
                    last_error_summary = ?
                WHERE id = ?
                """,
                (check.status_code, error_summary, incident_id),
            )
            _update_endpoint_state_failure(
                conn,
                endpoint_id=endpoint.id,
                new_status="DOWN",
                consecutive_failures=new_failures,
                first_failure_at=effective_first_failure,
                check=check,
                active_incident_id=incident_id,
            )
            return StateTransition(
                endpoint_id=endpoint.id,
                previous_status=prev_status,
                new_status="DOWN",
                applied=True,
                incident_id=incident_id,
                event_type=None,
            )

    if new_failures >= endpoint.failure_threshold:
        # Confirm downtime: open incident (guarded by partial unique index) & enqueue alert
        existing_open = _get_open_incident(conn, endpoint.id, active_incident_id)
        if existing_open is not None:
            incident_id = int(existing_open["id"])
            event_type = None
        else:
            cursor = conn.execute(
                """
                INSERT INTO incidents (
                    endpoint_id, started_at, confirmed_at, failure_count,
                    last_status_code, last_error_summary, status
                ) VALUES (?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    endpoint.id,
                    effective_first_failure,
                    check.checked_at,
                    new_failures,
                    check.status_code,
                    error_summary,
                ),
            )
            assert cursor.lastrowid is not None
            incident_id = int(cursor.lastrowid)

            enqueue_notification_event(
                conn,
                incident_id=incident_id,
                endpoint_id=endpoint.id,
                event_type="DOWNTIME",
                created_at=check.checked_at,
                payload={
                    "service_name": endpoint.name,
                    "endpoint_id": endpoint.id,
                    "incident_id": incident_id,
                    "status": "DOWN",
                    "status_code": check.status_code,
                    "error_summary": error_summary,
                    "consecutive_failures": new_failures,
                    "first_failure_at": effective_first_failure,
                    "confirmed_at": check.checked_at,
                },
            )
            event_type = "DOWNTIME"

        _update_endpoint_state_failure(
            conn,
            endpoint_id=endpoint.id,
            new_status="DOWN",
            consecutive_failures=new_failures,
            first_failure_at=effective_first_failure,
            check=check,
            active_incident_id=incident_id,
        )
        return StateTransition(
            endpoint_id=endpoint.id,
            previous_status=prev_status,
            new_status="DOWN",
            applied=True,
            incident_id=incident_id,
            event_type=event_type,
        )

    # Below threshold -> DEGRADED (no incident, no notification)
    _update_endpoint_state_failure(
        conn,
        endpoint_id=endpoint.id,
        new_status="DEGRADED",
        consecutive_failures=new_failures,
        first_failure_at=effective_first_failure,
        check=check,
        active_incident_id=None,
    )
    return StateTransition(
        endpoint_id=endpoint.id,
        previous_status=prev_status,
        new_status="DEGRADED",
        applied=True,
        incident_id=None,
        event_type=None,
    )


def _get_open_incident(
    conn: sqlite3.Connection,
    endpoint_id: str,
    active_incident_id: int | None,
) -> sqlite3.Row | None:
    if active_incident_id is not None:
        row = conn.execute(
            "SELECT * FROM incidents WHERE id = ? AND status = 'OPEN'",
            (active_incident_id,),
        ).fetchone()
        if row is not None:
            return row
    return conn.execute(
        "SELECT * FROM incidents WHERE endpoint_id = ? AND status = 'OPEN' LIMIT 1",
        (endpoint_id,),
    ).fetchone()


def _update_endpoint_state_failure(
    conn: sqlite3.Connection,
    *,
    endpoint_id: str,
    new_status: str,
    consecutive_failures: int,
    first_failure_at: str,
    check: CheckResult,
    active_incident_id: int | None,
) -> None:
    conn.execute(
        """
        UPDATE endpoint_state
        SET current_status = ?,
            consecutive_failures = ?,
            first_failure_at = ?,
            last_checked_at = ?,
            last_status_code = ?,
            last_response_time_ms = ?,
            active_incident_id = ?,
            updated_at = ?
        WHERE endpoint_id = ?
        """,
        (
            new_status,
            consecutive_failures,
            first_failure_at,
            check.checked_at,
            check.status_code,
            check.response_time_ms,
            active_incident_id,
            check.checked_at,
            endpoint_id,
        ),
    )
