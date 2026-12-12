"""Reusable, XSS-safe HTML/SVG UI components for API Sentinel."""

from __future__ import annotations

import html
from datetime import UTC, datetime, timedelta
from pathlib import Path

import streamlit as st

from api_sentinel.metrics import (
    WINDOW_HOURS,
    EndpointMetrics,
    expected_checks_for_window,
    get_observed_incident_duration_seconds,
)
from api_sentinel.notifier import format_duration_human
from dashboard.data_access import DashboardSnapshot

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def clean_html(markup: str) -> str:
    """Normalize custom HTML so Streamlit Markdown treats it as one raw HTML block.

    Indented, blank-line-separated HTML fragments are otherwise misparsed by
    Markdown as indented code blocks. Stripping each line and dropping blank
    lines guarantees the fragment starts with a block-level tag at column 0 and
    is never terminated early.
    """
    lines = (line.strip() for line in markup.strip().splitlines())
    return "\n".join(line for line in lines if line)


def render_html(markup: str, **_ignored: object) -> None:
    """Render a custom HTML fragment safely within the main app document."""
    st.markdown(clean_html(markup), unsafe_allow_html=True)


def esc(value: object) -> str:
    """HTML-escape any dynamic value before rendering inside custom HTML."""
    return html.escape(str(value), quote=True)


def load_logo_svg() -> str:
    """Load the original API Sentinel SVG logo."""
    logo_path = _ASSETS_DIR / "logo.svg"
    if logo_path.is_file():
        return logo_path.read_text(encoding="utf-8")
    return ""


def format_relative_age(minutes: float | None) -> str:
    """Format an age in minutes into a concise relative string."""
    if minutes is None:
        return "Never"
    mins = int(round(minutes))
    if mins < 1:
        return "Just now"
    if mins < 60:
        return f"{mins}m ago"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {rem_m}m ago"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h ago"


def status_pill_html(status: str) -> str:
    """Render a semantic status pill for UP, DEGRADED, DOWN, or UNKNOWN."""
    norm = status.upper()
    mapping = {
        "UP": ("pill-up", "dot-up", "Operational"),
        "OPERATIONAL": ("pill-up", "dot-up", "Operational"),
        "RECOVERED": ("pill-up", "dot-up", "Resolved"),
        "RESOLVED": ("pill-up", "dot-up", "Resolved"),
        "DEGRADED": ("pill-degraded", "dot-degraded", "Degraded"),
        "DOWN": ("pill-down", "dot-down", "Down"),
        "OPEN": ("pill-down", "dot-down", "Open"),
    }
    pill_cls, dot_cls, label = mapping.get(norm, ("pill-unknown", "dot-unknown", norm.title()))
    return (
        f'<span class="status-pill {pill_cls}">'
        f'<span class="status-dot {dot_cls}"></span>{esc(label)}'
        f"</span>"
    )


def render_brand_header_html(
    snapshot: DashboardSnapshot,
    *,
    repo_url: str | None = None,
) -> str:
    """Render the top API Sentinel header with status chips and optional GitHub link."""
    logo_svg = load_logo_svg()
    last_run = snapshot.last_run
    if last_run and last_run.get("finished_at"):
        last_run_txt = f"Last run: {esc(last_run['finished_at'])}"
        if snapshot.stale_minutes is not None:
            last_run_txt += f" ({esc(format_relative_age(snapshot.stale_minutes))})"
    else:
        last_run_txt = "Last run: None"

    fetched_txt = f"Snapshot: {snapshot.fetched_at.strftime('%H:%M:%S UTC')}"
    mode_chip = (
        '<span class="meta-chip meta-chip-demo">DEMO PREVIEW DATA</span>'
        if snapshot.is_demo
        else f'<span class="meta-chip">{esc(snapshot.mode.upper())} · READ-ONLY</span>'
    )
    repo_chip = ""
    if repo_url:
        repo_chip = (
            f'<span class="meta-chip">'
            f'<a href="{esc(repo_url)}" target="_blank" rel="noopener noreferrer">GitHub ↗</a>'
            f"</span>"
        )

    return f"""
    <div class="sentinel-header">
      <div class="sentinel-brand">
        {logo_svg}
        <div>
          <div class="sentinel-brand-title">API Sentinel</div>
          <div class="sentinel-brand-sub">API Monitoring &amp; Observability</div>
        </div>
      </div>
      <div class="sentinel-meta-row">
        {mode_chip}
        <span class="meta-chip mono">{last_run_txt}</span>
        <span class="meta-chip mono">{esc(fetched_txt)}</span>
        {repo_chip}
      </div>
    </div>
    """


def resolve_global_banner_state(snapshot: DashboardSnapshot) -> tuple[str, str, str, str]:
    """Determine (banner_cls, dot_cls, title, subtitle) without falsely showing UP."""
    if snapshot.db_missing:
        msg = snapshot.fetch_error or "No monitoring database snapshot is currently available."
        return (
            "status-banner-unknown",
            "dot-unknown",
            "Awaiting Monitoring Data",
            msg,
        )

    enabled_eps = [ep for ep in snapshot.endpoints if ep.get("enabled") == 1]
    if not enabled_eps or snapshot.last_run is None:
        return (
            "status-banner-unknown",
            "dot-unknown",
            "Awaiting Monitoring Data",
            "Monitoring has not completed an initial cycle yet.",
        )

    if snapshot.is_stale:
        age = format_relative_age(snapshot.stale_minutes)
        return (
            "status-banner-degraded",
            "dot-degraded",
            "Monitoring Data Stale",
            f"Last completed run was {age} (exceeds 75m threshold). Current live health cannot be verified.",
        )

    statuses = {str(ep.get("current_status", "UNKNOWN")) for ep in enabled_eps}
    if "DOWN" in statuses:
        down_count = sum(1 for ep in enabled_eps if ep.get("current_status") == "DOWN")
        return (
            "status-banner-down",
            "dot-down",
            "Service Disruption Detected",
            f"{down_count} monitored service(s) currently have confirmed downtime.",
        )
    if "DEGRADED" in statuses:
        deg_count = sum(1 for ep in enabled_eps if ep.get("current_status") == "DEGRADED")
        return (
            "status-banner-degraded",
            "dot-degraded",
            "Service Degradation Detected",
            f"{deg_count} monitored service(s) experienced recent failed check(s) below confirmation threshold.",
        )
    if statuses == {"UNKNOWN"}:
        return (
            "status-banner-unknown",
            "dot-unknown",
            "Awaiting Monitoring Data",
            "Endpoints are configured but awaiting initial check results.",
        )

    return (
        "status-banner-up",
        "dot-up",
        "All Systems Operational",
        f"All {len(enabled_eps)} enabled service(s) passed their latest scheduled check.",
    )


def render_global_banner_html(snapshot: DashboardSnapshot) -> str:
    """Render the global system status banner."""
    banner_cls, dot_cls, title, subtitle = resolve_global_banner_state(snapshot)
    fallback_note = ""
    if snapshot.using_fallback_cache and snapshot.fetch_error:
        fallback_note = f'<span class="meta-chip mono">{esc(snapshot.fetch_error)}</span>'

    return f"""
    <div class="status-banner {banner_cls}">
      <div class="banner-left">
        <span class="status-dot {dot_cls}"></span>
        <div>
          <div class="banner-title">{esc(title)}</div>
          <div class="banner-sub">{esc(subtitle)}</div>
        </div>
      </div>
      {fallback_note}
    </div>
    """


def render_kpi_grid_html(cards: list[dict[str, str]]) -> str:
    """Render a responsive 4-card KPI grid."""
    items_html: list[str] = []
    for card in cards:
        items_html.append(
            f"""
            <div class="kpi-card">
              <div class="kpi-header">
                <span class="kpi-label">{esc(card['label'])}</span>
              </div>
              <div class="kpi-value">{esc(card['value'])}</div>
              <div class="kpi-sub">{esc(card['sub'])}</div>
            </div>
            """
        )
    return f'<div class="kpi-grid">{"".join(items_html)}</div>'


def build_uptime_strip_slots(
    checks_30d: list[dict[str, object]],
    *,
    slots: int = 48,
    interval_minutes: int = 30,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    """Map recent checks into fixed 30-minute time buckets without fabricating missing checks."""
    ref_now = (now if now is not None else datetime.now(UTC)).replace(second=0, microsecond=0)
    # Align to 30m bucket boundary
    minute_floor = 0 if ref_now.minute < 30 else 30
    latest_bucket = ref_now.replace(minute=minute_floor)

    bucket_map: dict[datetime, dict[str, object]] = {}
    for row in checks_30d:
        raw_ts = str(row["checked_at"])
        dt = datetime.fromisoformat(raw_ts[:-1] + "+00:00" if raw_ts.endswith("Z") else raw_ts)
        b_min = 0 if dt.minute < 30 else 30
        b_key = dt.replace(minute=b_min, second=0, microsecond=0)
        bucket_map[b_key] = row

    output: list[dict[str, str]] = []
    for offset in range(slots - 1, -1, -1):
        b_dt = latest_bucket - timedelta(minutes=interval_minutes * offset)
        row = bucket_map.get(b_dt)
        if row is None:
            output.append(
                {
                    "cls": "strip-missing",
                    "tooltip": f"{b_dt.strftime('%Y-%m-%d %H:%M UTC')} — Missing check (No Data)",
                }
            )
        elif row.get("is_up") == 1:
            code = row.get("status_code")
            rt = row.get("response_time_ms")
            rt_txt = f"{float(rt):.1f} ms" if rt is not None else "N/A"
            output.append(
                {
                    "cls": "strip-up",
                    "tooltip": f"{row['checked_at']} — UP (HTTP {code}, {rt_txt})",
                }
            )
        else:
            err = row.get("error_message") or f"HTTP {row.get('status_code')}"
            output.append(
                {
                    "cls": "strip-down",
                    "tooltip": f"{row['checked_at']} — FAILED ({err})",
                }
            )
    return output


def render_uptime_strip_html(slots: list[dict[str, str]]) -> str:
    """Render a compact horizontal uptime strip with native hover tooltips."""
    cells = "".join(
        f'<span class="strip-cell {esc(s["cls"])}" title="{esc(s["tooltip"])}"></span>'
        for s in slots
    )
    return f'<div class="uptime-strip">{cells}</div>'


def _format_uptime_pct(value: float | None) -> str:
    return f"{value:.2f}%" if value is not None else "N/A"


def render_service_health_table_html(
    endpoints: list[dict[str, object]],
    metrics_by_window: dict[str, dict[str, EndpointMetrics]],
    checks_map: dict[str, list[dict[str, object]]],
    *,
    now: datetime | None = None,
) -> str:
    """Render the Overview service health table with status pills, multi-window uptime and strips."""
    rows_html: list[str] = []
    for ep in endpoints:
        ep_id = str(ep["id"])
        uptime_cells = ""
        for win in ("24h", "7d", "30d"):
            m = metrics_by_window.get(win, {}).get(ep_id)
            val = _format_uptime_pct(m.observed_uptime_pct if m is not None else None)
            uptime_cells += f'<td class="mono">{esc(val)}</td>'
        rt = ep.get("last_response_time_ms")
        rt_txt = f"{float(rt):.1f} ms" if rt is not None else "—"
        code = ep.get("last_status_code")
        code_txt = str(code) if code is not None else "—"
        checked = ep.get("last_checked_at") or "—"
        strip_slots = build_uptime_strip_slots(checks_map.get(ep_id, []), now=now)
        strip_html = render_uptime_strip_html(strip_slots)

        rows_html.append(
            f"""
            <tr>
              <td>
                <div class="service-name">{esc(ep['name'])}</div>
                <div class="service-url">{esc(ep['display_url'])}</div>
              </td>
              <td>{status_pill_html(str(ep.get('current_status', 'UNKNOWN')))}</td>
              <td class="mono">{esc(code_txt)}</td>
              <td class="mono">{esc(rt_txt)}</td>
              {uptime_cells}
              <td>{strip_html}</td>
              <td class="mono">{esc(checked)}</td>
            </tr>
            """
        )

    return f"""
    <div class="table-scroll">
      <table class="sentinel-table">
        <thead>
          <tr>
            <th>Service</th>
            <th>Status</th>
            <th>HTTP</th>
            <th>Latency</th>
            <th>Uptime 24h</th>
            <th>Uptime 7d</th>
            <th>Uptime 30d</th>
            <th>Recent Intervals (24h)</th>
            <th>Last Checked (UTC)</th>
          </tr>
        </thead>
        <tbody>
          {"".join(rows_html)}
        </tbody>
      </table>
    </div>
    """


def _notification_badge(label: str, sent: bool, *, applicable: bool = True) -> str:
    if not applicable:
        return f'<span class="notify-badge notify-na">{esc(label)}: N/A</span>'
    if sent:
        return f'<span class="notify-badge notify-sent">{esc(label)}: Sent</span>'
    return f'<span class="notify-badge notify-pending">{esc(label)}: Pending</span>'


def render_incident_card_html(
    incident: dict[str, object],
    endpoint_name: str,
    *,
    now: datetime | None = None,
) -> str:
    """Render a chronological incident timeline card."""
    status = str(incident["status"])
    duration_sec = get_observed_incident_duration_seconds(incident, now=now)
    duration_txt = format_duration_human(duration_sec)
    if status == "OPEN":
        duration_txt = f"{duration_txt} (ongoing, observed)"
    else:
        duration_txt = f"{duration_txt} (observed)"

    http_code = incident.get("last_status_code")
    http_txt = f"HTTP {http_code}" if http_code is not None else "No HTTP Response"
    err_txt = incident.get("last_error_summary") or "Check failed"
    resolved_txt = incident.get("resolved_at") or "Ongoing"

    failure_count = incident.get("failure_count")
    failure_txt = str(failure_count) if failure_count is not None else "—"

    down_notified = incident.get("down_notified") == 1
    recovery_notified = incident.get("recovery_notified") == 1
    down_badge = _notification_badge("Downtime Alert", down_notified)
    recovery_badge = _notification_badge(
        "Recovery Alert", recovery_notified, applicable=(status == "RESOLVED")
    )

    return f"""
    <div class="incident-card">
      <div class="incident-top">
        <div>
          <span class="service-name">{esc(endpoint_name)}</span>
          <span class="mono" style="color:#71717A; font-size:0.78rem; margin-left:8px;">
            Incident #{esc(incident['id'])}
          </span>
        </div>
        {status_pill_html(status)}
      </div>
      <div class="banner-sub">{esc(http_txt)} · {esc(err_txt)}</div>
      <div class="incident-grid">
        <div>
          <div class="incident-field-label">First Failure (UTC)</div>
          <div class="incident-field-val">{esc(incident['started_at'])}</div>
        </div>
        <div>
          <div class="incident-field-label">Confirmed Down (UTC)</div>
          <div class="incident-field-val">{esc(incident['confirmed_at'])}</div>
        </div>
        <div>
          <div class="incident-field-label">Recovered (UTC)</div>
          <div class="incident-field-val">{esc(resolved_txt)}</div>
        </div>
        <div>
          <div class="incident-field-label">Observed Duration</div>
          <div class="incident-field-val">{esc(duration_txt)}</div>
        </div>
        <div>
          <div class="incident-field-label">Failed Checks</div>
          <div class="incident-field-val">{esc(failure_txt)}</div>
        </div>
      </div>
      <div class="notify-row">{down_badge}{recovery_badge}</div>
    </div>
    """


def render_state_card_html(title: str, body: str) -> str:
    """Render a clean bordered empty or error state card."""
    return f"""
    <div class="state-card">
      <div class="state-card-title">{esc(title)}</div>
      <div class="state-card-body">{esc(body)}</div>
    </div>
    """


def compute_aggregate_overview_kpis(
    enabled_endpoints: list[dict[str, object]],
    metrics_map: dict[str, EndpointMetrics],
    open_incidents_count: int,
    window: str,
) -> list[dict[str, str]]:
    """Compute the 4 Overview KPI cards strictly from completed checks across enabled services."""
    total_enabled = len(enabled_endpoints)
    up_count = sum(1 for ep in enabled_endpoints if ep.get("current_status") == "UP")

    total_checks = 0
    total_up_checks = 0
    weighted_latency_sum = 0.0
    latency_check_weight = 0

    for ep in enabled_endpoints:
        m = metrics_map.get(str(ep["id"]))
        if m is None or not m.has_data:
            continue
        total_checks += m.total_checks
        total_up_checks += m.successful_checks
        if m.avg_response_time_ms is not None and m.successful_checks > 0:
            weighted_latency_sum += m.avg_response_time_ms * m.successful_checks
            latency_check_weight += m.successful_checks

    expected_per_endpoint = expected_checks_for_window(window) * total_enabled
    coverage_pct = (
        min(100.0, (total_checks / expected_per_endpoint) * 100.0)
        if expected_per_endpoint > 0
        else 0.0
    )

    uptime_val = (
        f"{(total_up_checks / total_checks) * 100.0:.2f}%"
        if total_checks > 0
        else "N/A"
    )
    uptime_sub = (
        f"{total_up_checks}/{total_checks} checks passed · {coverage_pct:.0f}% sample coverage ({window})"
        if total_checks > 0
        else f"No completed checks in {window}"
    )

    avg_rt_val = (
        f"{weighted_latency_sum / latency_check_weight:.1f} ms"
        if latency_check_weight > 0
        else "N/A"
    )
    avg_rt_sub = (
        f"Mean across {latency_check_weight} successful check(s)"
        if latency_check_weight > 0
        else "No successful checks in window"
    )

    return [
        {
            "label": "Monitored Services",
            "value": f"{up_count} / {total_enabled}" if total_enabled > 0 else "0",
            "sub": f"{up_count} operational · {total_enabled} enabled",
        },
        {
            "label": f"Observed Uptime ({window})",
            "value": uptime_val,
            "sub": uptime_sub,
        },
        {
            "label": f"Avg Response Time ({window})",
            "value": avg_rt_val,
            "sub": avg_rt_sub,
        },
        {
            "label": "Active Incidents",
            "value": str(open_incidents_count),
            "sub": "Confirmed ongoing disruptions",
        },
    ]
