"""Page view renderers for Overview, Service Details, and Incident History."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import streamlit as st

from api_sentinel.metrics import WINDOW_HOURS, expected_checks_for_window
from dashboard.charts import (
    build_daily_uptime_heatmap,
    build_latency_comparison_chart,
    build_service_latency_chart,
    filter_checks_by_window,
)
from dashboard.components import (
    compute_aggregate_overview_kpis,
    esc,
    render_html,
    render_incident_card_html,
    render_kpi_grid_html,
    render_service_health_table_html,
    render_state_card_html,
    status_pill_html,
)
from dashboard.data_access import DashboardSnapshot


def _parse_utc(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _jump_to_service(endpoint_id: str) -> None:
    """Navigate to Service Details before the navigation widget is instantiated."""
    st.session_state["selected_endpoint_id"] = endpoint_id
    st.session_state["service_details_selector"] = endpoint_id
    st.session_state["active_view"] = "Service Details"


def render_overview_view(snapshot: DashboardSnapshot, window: str) -> None:
    """Render the primary Overview dashboard."""
    if snapshot.db_missing:
        render_html(
            render_state_card_html(
                "No Monitoring Snapshot Found",
                snapshot.fetch_error
                or "Run the monitoring CLI or generate a demo database to inspect telemetry.",
            ),
            unsafe_allow_html=True,
        )
        return

    enabled_eps = [ep for ep in snapshot.endpoints if ep.get("enabled") == 1]
    disabled_eps = [ep for ep in snapshot.endpoints if ep.get("enabled") != 1]
    metrics_map = snapshot.metrics_by_window.get(window, {})

    kpis = compute_aggregate_overview_kpis(
        enabled_endpoints=enabled_eps,
        metrics_map=metrics_map,
        open_incidents_count=snapshot.incident_counts.get("open", 0),
        window=window,
    )
    render_html(render_kpi_grid_html(kpis), unsafe_allow_html=True)

    # Service Health Table
    render_html(
        """
        <div class="section-header">
          <span class="section-title">Service Health</span>
          <span class="section-caption">Hover interval bars for check timestamps &amp; latency · Gray bars indicate missing intervals</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not enabled_eps:
        render_html(
            render_state_card_html(
                "No Enabled Endpoints",
                "Enable at least one public endpoint in config/endpoints.yaml to begin monitoring.",
            ),
            unsafe_allow_html=True,
        )
    else:
        render_html(
            render_service_health_table_html(
                enabled_eps,
                metrics_by_window=snapshot.metrics_by_window,
                checks_map=snapshot.checks_30d,
            ),
            unsafe_allow_html=True,
        )

        # Intuitive jump to Service Details
        col_sel, col_btn = st.columns([3, 1])
        with col_sel:
            ep_options = {str(ep["id"]): f"{ep['name']} ({ep['id']})" for ep in enabled_eps}
            chosen_id = st.selectbox(
                "Inspect service details",
                options=list(ep_options.keys()),
                format_func=lambda eid: ep_options[eid],
                key="overview_service_jump",
                label_visibility="collapsed",
            )
        with col_btn:
            st.button(
                "View Service Details →",
                width="stretch",
                on_click=_jump_to_service,
                args=(chosen_id,),
            )

    # Response Time Comparison Chart
    render_html(
        f"""
        <div class="section-header" style="margin-top:20px;">
          <span class="section-title">Response Time History ({esc(window)})</span>
          <span class="section-caption">UTC time axis · Disconnected lines indicate missing monitoring intervals</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    fig = build_latency_comparison_chart(enabled_eps, snapshot.checks_30d, window)
    if fig is None:
        render_html(
            render_state_card_html(
                f"No Check Data in {window} Window",
                "No completed checks were recorded during this time range.",
            ),
            unsafe_allow_html=True,
        )
    else:
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    # Separate Disabled Endpoints section
    if disabled_eps:
        with st.expander(f"Disabled Endpoints ({len(disabled_eps)}) — excluded from aggregate metrics"):
            rows_html = "".join(
                f"""
                <tr>
                  <td><div class="service-name">{esc(ep['name'])}</div><div class="service-url">{esc(ep['display_url'])}</div></td>
                  <td>{status_pill_html('DISABLED')}</td>
                  <td class="mono">{esc(ep.get('last_checked_at') or 'Never')}</td>
                </tr>
                """
                for ep in disabled_eps
            )
            render_html(
                f"""
                <div class="table-scroll">
                  <table class="sentinel-table">
                    <thead><tr><th>Service</th><th>State</th><th>Last Checked (UTC)</th></tr></thead>
                    <tbody>{rows_html}</tbody>
                  </table>
                </div>
                """,
                unsafe_allow_html=True,
            )


def render_service_details_view(snapshot: DashboardSnapshot, window: str) -> None:
    """Render the single-service deep-dive view."""
    if snapshot.db_missing or not snapshot.endpoints:
        render_html(
            render_state_card_html(
                "No Services Available",
                snapshot.fetch_error or "No configured services found in the monitoring database.",
            ),
            unsafe_allow_html=True,
        )
        return

    ep_map = {str(ep["id"]): ep for ep in snapshot.endpoints}
    ep_ids = list(ep_map.keys())
    default_id = st.session_state.get("selected_endpoint_id")
    if default_id not in ep_map:
        default_id = ep_ids[0]

    selected_id = st.selectbox(
        "Select Service",
        options=ep_ids,
        index=ep_ids.index(default_id),
        format_func=lambda eid: f"{ep_map[eid]['name']} {'(Disabled)' if ep_map[eid]['enabled'] != 1 else ''}",
        key="service_details_selector",
    )
    st.session_state["selected_endpoint_id"] = selected_id
    ep = ep_map[selected_id]

    desc = ep.get("description") or "Configured public HTTP endpoint."
    raw_statuses = ep.get("expected_statuses")
    try:
        parsed_statuses = json.loads(raw_statuses) if isinstance(raw_statuses, str) else raw_statuses
        expected_txt = ", ".join(str(s) for s in parsed_statuses) if parsed_statuses else "200"
    except (ValueError, TypeError):
        expected_txt = "200"
    render_html(
        f"""
        <div class="incident-card" style="margin-top:8px;">
          <div class="incident-top">
            <div>
              <span class="service-name" style="font-size:1.05rem;">{esc(ep['name'])}</span>
              <div class="service-url">{esc(ep['display_url'])}</div>
            </div>
            {status_pill_html(str(ep.get('current_status', 'UNKNOWN')) if ep.get('enabled') == 1 else 'DISABLED')}
          </div>
          <div class="banner-sub">{esc(desc)}</div>
          <div class="incident-grid">
            <div><div class="incident-field-label">Method</div><div class="incident-field-val">{esc(ep['method'])}</div></div>
            <div><div class="incident-field-label">Expected Status</div><div class="incident-field-val">{esc(expected_txt)}</div></div>
            <div><div class="incident-field-label">Timeout</div><div class="incident-field-val">{esc(ep['timeout_seconds'])}s</div></div>
            <div><div class="incident-field-label">Failure Threshold</div><div class="incident-field-val">{esc(ep['failure_threshold'])} consecutive</div></div>
            <div><div class="incident-field-label">Latest Check (UTC)</div><div class="incident-field-val">{esc(ep.get('last_checked_at') or 'None')}</div></div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    m = snapshot.metrics_by_window.get(window, {}).get(selected_id)
    uptime_val = f"{m.observed_uptime_pct:.2f}%" if m and m.observed_uptime_pct is not None else "N/A"
    avg_val = f"{m.avg_response_time_ms:.1f} ms" if m and m.avg_response_time_ms is not None else "N/A"
    med_val = f"{m.median_response_time_ms:.1f} ms" if m and m.median_response_time_ms is not None else "N/A"
    p95_val = f"{m.p95_response_time_ms:.1f} ms" if m and m.p95_response_time_ms is not None else "N/A"
    http_val = f"HTTP {ep['last_status_code']}" if ep.get("last_status_code") is not None else "—"
    total_checks = m.total_checks if m else 0
    failed_checks = m.failed_checks if m else 0
    coverage_val = (
        f"{m.sample_coverage_pct:.0f}%"
        if m is not None and m.sample_coverage_pct is not None
        else "0%"
    )
    expected_samples = expected_checks_for_window(window)
    consecutive = int(ep.get("consecutive_failures", 0) or 0)

    kpis = [
        {
            "label": f"Observed Uptime ({window})",
            "value": uptime_val,
            "sub": f"{m.successful_checks}/{total_checks} checks passed" if m and m.has_data else "No checks in window",
        },
        {
            "label": f"Sample Coverage ({window})",
            "value": coverage_val,
            "sub": f"{total_checks} of ~{expected_samples} expected samples",
        },
        {
            "label": f"Latency Avg / p95 ({window})",
            "value": avg_val,
            "sub": f"Median: {med_val} · p95: {p95_val}",
        },
        {
            "label": "Consecutive Failures",
            "value": str(consecutive),
            "sub": f"Threshold {ep['failure_threshold']} · Latest {http_val} · {failed_checks} failed in window",
        },
    ]
    render_html(render_kpi_grid_html(kpis), unsafe_allow_html=True)

    checks_30d = snapshot.checks_30d.get(selected_id, [])

    render_html(
        f"""
        <div class="section-header">
          <span class="section-title">Latency &amp; Failure Timeline ({esc(window)})</span>
          <span class="section-caption">Red × markers indicate failed checks · Gaps &gt;75m are not interpolated</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    svc_fig = build_service_latency_chart(str(ep["name"]), checks_30d, window)
    if svc_fig is None:
        render_html(
            render_state_card_html(
                f"No Checks in {window} Window",
                "No monitoring results were recorded for this endpoint in the selected range.",
            ),
            unsafe_allow_html=True,
        )
    else:
        st.plotly_chart(svc_fig, width="stretch", config={"displayModeBar": False})

    render_html(
        """
        <div class="section-header">
          <span class="section-title">30-Day Daily Uptime Heatmap</span>
          <span class="section-caption">Hover daily tiles for pass/fail counts · Gray indicates no data recorded</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    heatmap_fig = build_daily_uptime_heatmap(checks_30d)
    st.plotly_chart(heatmap_fig, width="stretch", config={"displayModeBar": False})

    # Recent Check History (bounded to 50 rows for responsiveness)
    window_checks = list(reversed(filter_checks_by_window(checks_30d, window)))[:50]
    render_html(
        f"""
        <div class="section-header">
          <span class="section-title">Recent Check History</span>
          <span class="section-caption">Showing latest {len(window_checks)} check(s) in {esc(window)}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if not window_checks:
        render_html(
            render_state_card_html("No Recent Checks", "No checks recorded in the selected window."),
            unsafe_allow_html=True,
        )
    else:
        rows_html = []
        for c in window_checks:
            is_up = c.get("is_up") == 1
            pill = status_pill_html("UP" if is_up else "DOWN")
            code = str(c["status_code"]) if c.get("status_code") is not None else "—"
            rt = f"{float(c['response_time_ms']):.1f} ms" if c.get("response_time_ms") is not None else "—"
            err = c.get("error_message") or ("OK" if is_up else "Check failed")
            rows_html.append(
                f"""
                <tr>
                  <td class="mono">{esc(c['checked_at'])}</td>
                  <td>{pill}</td>
                  <td class="mono">{esc(code)}</td>
                  <td class="mono">{esc(rt)}</td>
                  <td>{esc(err)}</td>
                </tr>
                """
            )
        render_html(
            f"""
            <div class="table-scroll">
              <table class="sentinel-table">
                <thead><tr><th>Timestamp (UTC)</th><th>Result</th><th>HTTP</th><th>Latency</th><th>Summary</th></tr></thead>
                <tbody>{"".join(rows_html)}</tbody>
              </table>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # Associated Incidents
    ep_incidents = [inc for inc in snapshot.incidents if inc.get("endpoint_id") == selected_id]
    render_html(
        """
        <div class="section-header">
          <span class="section-title">Service Incident History</span>
          <span class="section-caption">Observed incident timeline for this service</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if not ep_incidents:
        render_html(
            render_state_card_html("No Incidents Recorded", "This service has no recorded incidents."),
            unsafe_allow_html=True,
        )
    else:
        for inc in ep_incidents[:20]:
            render_html(
                render_incident_card_html(inc, str(ep["name"])),
                unsafe_allow_html=True,
            )


def render_incident_history_view(snapshot: DashboardSnapshot, window: str) -> None:
    """Render the Incident History & audit timeline view."""
    if snapshot.db_missing:
        render_html(
            render_state_card_html(
                "No Incident Data Available",
                snapshot.fetch_error or "Monitoring database snapshot is not loaded.",
            ),
            unsafe_allow_html=True,
        )
        return

    counts = snapshot.incident_counts
    ep_names = {str(ep["id"]): str(ep["name"]) for ep in snapshot.endpoints}

    kpis = [
        {
            "label": "Active Incidents",
            "value": str(counts.get("open", 0)),
            "sub": "Currently unresolved disruptions",
        },
        {
            "label": "Resolved Incidents",
            "value": str(counts.get("resolved", 0)),
            "sub": "Historical recovered outages",
        },
        {
            "label": "Total Recorded",
            "value": str(counts.get("total", 0)),
            "sub": "Retained across restarts",
        },
    ]
    render_html(render_kpi_grid_html(kpis), unsafe_allow_html=True)

    col_ep, col_st, col_rng = st.columns(3)
    with col_ep:
        ep_filter_opts = ["ALL"] + list(ep_names.keys())
        ep_filter = st.selectbox(
            "Filter by Service",
            options=ep_filter_opts,
            format_func=lambda x: "All Services" if x == "ALL" else ep_names.get(x, x),
            key="inc_ep_filter",
        )
    with col_st:
        status_filter = st.selectbox(
            "Filter by Status",
            options=["ALL", "OPEN", "RESOLVED"],
            format_func=lambda x: "All Statuses" if x == "ALL" else x,
            key="inc_status_filter",
        )
    with col_rng:
        apply_window = st.selectbox(
            "Time Range",
            options=[window, "ALL"],
            format_func=lambda x: "All Retained History" if x == "ALL" else f"Last {x}",
            key="inc_window_filter",
        )

    filtered: list[dict[str, object]] = []
    now_utc = datetime.now(UTC)
    for inc in snapshot.incidents:
        if ep_filter != "ALL" and inc.get("endpoint_id") != ep_filter:
            continue
        if status_filter != "ALL" and inc.get("status") != status_filter:
            continue
        if apply_window != "ALL":
            cutoff_hours = WINDOW_HOURS[apply_window]
            confirmed_dt = _parse_utc(str(inc["confirmed_at"]))
            if (now_utc - confirmed_dt).total_seconds() > cutoff_hours * 3600:
                continue
        filtered.append(inc)

    render_html(
        f"""
        <div class="section-header" style="margin-top:12px;">
          <span class="section-title">Incident Timeline</span>
          <span class="section-caption">Showing {len(filtered)} incident(s) · Observed duration spans first failure to sampled recovery</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not filtered:
        empty_title = "No Active Incidents" if status_filter == "OPEN" else "No Historical Incidents"
        render_html(
            render_state_card_html(
                empty_title,
                "No incidents match the selected service, status, and time-range filters.",
            ),
            unsafe_allow_html=True,
        )
        return

    for inc in filtered:
        ep_id = str(inc["endpoint_id"])
        render_html(
            render_incident_card_html(inc, ep_names.get(ep_id, ep_id)),
            unsafe_allow_html=True,
        )
