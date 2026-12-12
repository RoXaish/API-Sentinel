"""Discord webhook notification builder and persistent outbox dispatcher."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import requests

from api_sentinel.checker import utc_now_iso
from api_sentinel.db import (
    get_pending_notifications,
    mark_notification_sent,
    record_notification_failure,
)

logger = logging.getLogger("api_sentinel.notifier")

COLOR_DOWNTIME = 0xEF4444  # Restrained Red
COLOR_RECOVERY = 0x10B981  # Restrained Emerald

DEFAULT_TIMEOUT_SECONDS = 10
MAX_OUTBOX_ATTEMPTS = 5
MAX_IN_PROCESS_RETRIES = 3


@dataclass(frozen=True, slots=True)
class DispatchSummary:
    """Summary of a notification outbox dispatch pass."""

    pending_found: int
    sent: int
    deferred: int
    failed: int
    skipped_no_webhook: bool
    dry_run: bool
    previews: tuple[dict[str, object], ...] = ()


def format_duration_human(seconds: int | None) -> str:
    """Format observed duration in seconds into a concise human-readable string."""
    if seconds is None:
        return "Unknown"
    if seconds < 60:
        return f"{seconds}s"
    minutes, rem_s = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {rem_s}s"
    hours, rem_m = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {rem_m}m"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h {rem_m}m"


def build_discord_payload(event_type: str, payload: dict[str, object]) -> dict[str, object]:
    """Build a sanitized Discord webhook payload with allowed_mentions disabled."""
    service_name = str(payload.get("service_name", payload.get("endpoint_id", "Unknown Service")))
    incident_id = payload.get("incident_id", "N/A")

    if event_type == "DOWNTIME":
        status_code = payload.get("status_code")
        error_summary = str(payload.get("error_summary") or "Check failed")
        reason_value = f"HTTP {status_code} ({error_summary})" if status_code is not None else error_summary

        embed = {
            "title": f"Service Down: {service_name}",
            "color": COLOR_DOWNTIME,
            "fields": [
                {"name": "Service", "value": service_name, "inline": True},
                {"name": "Status", "value": "DOWN", "inline": True},
                {"name": "Incident ID", "value": f"#{incident_id}", "inline": True},
                {"name": "Reason", "value": reason_value[:256], "inline": False},
                {
                    "name": "Consecutive Failures",
                    "value": str(payload.get("consecutive_failures", "N/A")),
                    "inline": True,
                },
                {
                    "name": "First Failure (UTC)",
                    "value": str(payload.get("first_failure_at", "N/A")),
                    "inline": True,
                },
                {
                    "name": "Confirmed At (UTC)",
                    "value": str(payload.get("confirmed_at", "N/A")),
                    "inline": True,
                },
            ],
            "footer": {"text": "API Sentinel · Automated Incident Alert"},
            "timestamp": str(payload.get("confirmed_at") or utc_now_iso()),
        }
    elif event_type == "RECOVERY":
        status_code = payload.get("status_code")
        rt_ms = payload.get("response_time_ms")
        duration_sec = payload.get("observed_duration_seconds")
        duration_int = int(duration_sec) if isinstance(duration_sec, int | float) else None

        embed = {
            "title": f"Service Recovered: {service_name}",
            "color": COLOR_RECOVERY,
            "fields": [
                {"name": "Service", "value": service_name, "inline": True},
                {"name": "Status", "value": "RECOVERED", "inline": True},
                {"name": "Incident ID", "value": f"#{incident_id}", "inline": True},
                {
                    "name": "HTTP Status",
                    "value": str(status_code) if status_code is not None else "N/A",
                    "inline": True,
                },
                {
                    "name": "Response Time",
                    "value": f"{rt_ms} ms" if rt_ms is not None else "N/A",
                    "inline": True,
                },
                {
                    "name": "Observed Duration",
                    "value": format_duration_human(duration_int),
                    "inline": True,
                },
                {
                    "name": "Recovered At (UTC)",
                    "value": str(payload.get("recovered_at", "N/A")),
                    "inline": False,
                },
            ],
            "footer": {"text": "API Sentinel · Observed Recovery (30m sampled)"},
            "timestamp": str(payload.get("recovered_at") or utc_now_iso()),
        }
    else:
        raise ValueError(f"Unsupported notification event_type: {event_type}")

    return {
        "username": "API Sentinel",
        "allowed_mentions": {"parse": []},
        "embeds": [embed],
    }


def _extract_retry_after_seconds(response: requests.Response) -> float | None:
    """Safely extract Discord Retry-After seconds from header or JSON body."""
    header_val = response.headers.get("Retry-After")
    if header_val is not None:
        try:
            val = float(header_val)
            if val >= 0:
                return val
        except ValueError:
            pass
    try:
        body = response.json()
        if isinstance(body, dict) and "retry_after" in body:
            val = float(body["retry_after"])
            if val >= 0:
                return val
    except Exception:
        pass
    return None


def _send_webhook_with_retries(
    webhook_url: str,
    discord_payload: dict[str, object],
    *,
    session: requests.Session,
    sleep_fn: Callable[[float], None],
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = MAX_IN_PROCESS_RETRIES,
) -> tuple[bool, str | None, bool, float | None]:
    """Attempt Discord webhook delivery with bounded retries.

    Returns (success, sanitized_error, is_permanent_error, suggested_retry_delay_sec).
    """
    for attempt in range(1, max_retries + 1):
        try:
            resp = session.post(
                webhook_url,
                json=discord_payload,
                timeout=timeout_seconds,
                allow_redirects=False,
            )
            status = int(resp.status_code)
            resp.close()

            if status in (200, 204):
                return True, None, False, None

            if status == 429:
                retry_after = _extract_retry_after_seconds(resp) or float(attempt * 2)
                if retry_after <= 10.0 and attempt < max_retries:
                    sleep_fn(retry_after)
                    continue
                return False, f"Rate limited (HTTP 429, retry_after={retry_after:.1f}s)", False, retry_after

            if status in (400, 401, 403, 404):
                return False, f"Invalid webhook configuration or payload (HTTP {status})", True, None

            if status >= 500:
                if attempt < max_retries:
                    sleep_fn(float(2 ** (attempt - 1)))
                    continue
                return False, f"Discord server error (HTTP {status})", False, 60.0

            return False, f"Unexpected Discord response (HTTP {status})", False, 60.0

        except requests.exceptions.Timeout:
            if attempt < max_retries:
                sleep_fn(float(2 ** (attempt - 1)))
                continue
            return False, f"Webhook request timed out after {timeout_seconds}s", False, 60.0
        except requests.exceptions.RequestException as exc:
            if attempt < max_retries:
                sleep_fn(float(2 ** (attempt - 1)))
                continue
            return False, f"Webhook network error ({type(exc).__name__})", False, 60.0

    return False, "Exhausted in-process retry attempts", False, 60.0


def dispatch_pending_notifications(
    conn: sqlite3.Connection,
    *,
    webhook_url: str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> DispatchSummary:
    """Process eligible PENDING notifications in notification_outbox.

    Best-effort delivery: failures are recorded per outbox row and never block
    subsequent notifications or roll back monitoring data. Note that exactly-once
    delivery cannot be guaranteed if Discord accepts a request but the response
    acknowledgment is lost over the network.
    """
    ref_now = now if now is not None else datetime.now(UTC)
    now_iso = ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")

    pending = get_pending_notifications(conn, now_iso=now_iso)
    if not pending:
        return DispatchSummary(
            pending_found=0,
            sent=0,
            deferred=0,
            failed=0,
            skipped_no_webhook=False,
            dry_run=dry_run,
        )

    if dry_run:
        previews = tuple(
            build_discord_payload(str(item["event_type"]), json.loads(str(item["payload_json"])))
            for item in pending
        )
        return DispatchSummary(
            pending_found=len(pending),
            sent=0,
            deferred=0,
            failed=0,
            skipped_no_webhook=False,
            dry_run=True,
            previews=previews,
        )

    resolved_url = (webhook_url if webhook_url is not None else os.getenv("DISCORD_WEBHOOK_URL", "")).strip()
    if not resolved_url:
        logger.info(
            "DISCORD_WEBHOOK_URL not configured; %d pending notification(s) retained in outbox.",
            len(pending),
        )
        return DispatchSummary(
            pending_found=len(pending),
            sent=0,
            deferred=len(pending),
            failed=0,
            skipped_no_webhook=True,
            dry_run=False,
        )

    if not resolved_url.startswith("https://"):
        logger.error("DISCORD_WEBHOOK_URL must use https:// scheme; skipping dispatch.")
        return DispatchSummary(
            pending_found=len(pending),
            sent=0,
            deferred=len(pending),
            failed=0,
            skipped_no_webhook=True,
            dry_run=False,
        )

    sent_count = 0
    deferred_count = 0
    failed_count = 0

    own_session = session is None
    active_session = session if session is not None else requests.Session()
    try:
        for item in pending:
            notif_id = int(item["id"])
            incident_id = int(item["incident_id"])
            event_type = str(item["event_type"])
            attempt_count = int(item["attempt_count"])
            payload = json.loads(str(item["payload_json"]))
            discord_payload = build_discord_payload(event_type, payload)

            ok, error_msg, is_permanent, retry_delay = _send_webhook_with_retries(
                resolved_url,
                discord_payload,
                session=active_session,
                sleep_fn=sleep_fn,
            )

            attempted_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            if ok:
                mark_notification_sent(
                    conn,
                    notification_id=notif_id,
                    incident_id=incident_id,
                    event_type=event_type,
                    attempted_at=attempted_iso,
                )
                sent_count += 1
            else:
                next_attempt_num = attempt_count + 1
                permanent = is_permanent or next_attempt_num >= MAX_OUTBOX_ATTEMPTS
                next_retry_iso: str | None = None
                if not permanent:
                    backoff = retry_delay if retry_delay is not None else float(min(3600, 60 * (2 ** attempt_count)))
                    next_retry_iso = (ref_now + timedelta(seconds=backoff)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    deferred_count += 1
                else:
                    failed_count += 1

                record_notification_failure(
                    conn,
                    notification_id=notif_id,
                    attempted_at=attempted_iso,
                    next_retry_at=next_retry_iso,
                    error_message=error_msg or "Delivery failed",
                    permanent=permanent,
                )
                logger.warning(
                    "Notification #%s (%s) delivery failed: %s (permanent=%s)",
                    notif_id,
                    event_type,
                    error_msg,
                    permanent,
                )
    finally:
        if own_session:
            active_session.close()

    return DispatchSummary(
        pending_found=len(pending),
        sent=sent_count,
        deferred=deferred_count,
        failed=failed_count,
        skipped_no_webhook=False,
        dry_run=False,
    )
