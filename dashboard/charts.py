"""Interactive Plotly chart builders for API Sentinel."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import plotly.graph_objects as go

from api_sentinel.metrics import WINDOW_HOURS

_SERIES_COLORS = (
    "#60A5FA",  # Blue
    "#10B981",  # Emerald
    "#A78BFA",  # Violet
    "#F59E0B",  # Amber
    "#38BDF8",  # Sky
)

GAP_BREAK_MINUTES = 75


def _parse_utc(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def filter_checks_by_window(
    checks: list[dict[str, object]],
    window: str,
    *,
    now: datetime | None = None,
) -> list[dict[str, object]]:
    """Filter a list of check dictionaries to the selected window ('24h', '7d', '30d')."""
    if window not in WINDOW_HOURS:
        raise ValueError(f"Unsupported window: {window}")
    ref_now = now if now is not None else datetime.now(UTC)
    cutoff = ref_now - timedelta(hours=WINDOW_HOURS[window])
    return [c for c in checks if _parse_utc(str(c["checked_at"])) >= cutoff]


def insert_gap_breaks(
    checks: list[dict[str, object]],
    *,
    gap_threshold_minutes: int = GAP_BREAK_MINUTES,
) -> tuple[list[datetime | None], list[float | None], list[str]]:
    """Convert sorted checks into x/y/hover arrays with None breaks for missing intervals."""
    xs: list[datetime | None] = []
    ys: list[float | None] = []
    hovers: list[str] = []

    prev_dt: datetime | None = None
    for row in checks:
        dt = _parse_utc(str(row["checked_at"]))
        if prev_dt is not None:
            delta_min = (dt - prev_dt).total_seconds() / 60.0
            if delta_min > gap_threshold_minutes:
                # Insert explicit None so Plotly connectgaps=False breaks the line
                xs.append(prev_dt + timedelta(minutes=1))
                ys.append(None)
                hovers.append("")

        rt = row.get("response_time_ms")
        is_up = bool(row.get("is_up") == 1)
        status_code = row.get("status_code")
        status_txt = f"HTTP {status_code}" if status_code is not None else (row.get("error_type") or "Error")
        state_txt = "UP" if is_up else "FAIL"

        xs.append(dt)
        ys.append(float(rt) if rt is not None else None)
        rt_txt = f"{float(rt):.1f} ms" if rt is not None else "N/A"
        hovers.append(
            f"{dt.strftime('%Y-%m-%d %H:%M UTC')}<br>"
            f"Result: {state_txt} ({status_txt})<br>"
            f"Latency: {rt_txt}"
        )
        prev_dt = dt

    return xs, ys, hovers


def build_latency_comparison_chart(
    endpoints: list[dict[str, object]],
    checks_by_ep: dict[str, list[dict[str, object]]],
    window: str,
    *,
    now: datetime | None = None,
) -> go.Figure | None:
    """Build a multi-series Plotly latency chart with connectgaps=False."""
    fig = go.Figure()
    has_any_points = False

    for idx, ep in enumerate(endpoints):
        ep_id = str(ep["id"])
        filtered = filter_checks_by_window(checks_by_ep.get(ep_id, []), window, now=now)
        if not filtered:
            continue

        xs, ys, hovers = insert_gap_breaks(filtered)
        if not xs:
            continue

        has_any_points = True
        color = _SERIES_COLORS[idx % len(_SERIES_COLORS)]
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=ys,
                name=str(ep["name"]),
                mode="lines",
                connectgaps=False,
                line={"color": color, "width": 2},
                text=hovers,
                hovertemplate="%{text}<extra>%{fullData.name}</extra>",
            )
        )

    if not has_any_points:
        return None

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, sans-serif", "color": "#A1A1AA", "size": 12},
        height=320,
        margin={"l": 12, "r": 12, "t": 36, "b": 12},
        hovermode="x unified",
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0,
            "font": {"color": "#FAFAFA", "size": 11},
        },
        xaxis={
            "title": None,
            "gridcolor": "#1E1E22",
            "zeroline": False,
            "tickformat": "%b %d\n%H:%M" if window != "24h" else "%H:%M",
        },
        yaxis={
            "title": "Response Time (ms)",
            "gridcolor": "#1E1E22",
            "zeroline": False,
            "rangemode": "tozero",
        },
    )
    return fig


def build_service_latency_chart(
    service_name: str,
    checks: list[dict[str, object]],
    window: str,
    *,
    now: datetime | None = None,
) -> go.Figure | None:
    """Build a single-service latency chart highlighting failed checks and gaps."""
    filtered = filter_checks_by_window(checks, window, now=now)
    if not filtered:
        return None

    xs, ys, hovers = insert_gap_breaks(filtered)
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            name=service_name,
            mode="lines",
            connectgaps=False,
            line={"color": "#60A5FA", "width": 2},
            text=hovers,
            hovertemplate="%{text}<extra></extra>",
        )
    )

    # Overlay failed check markers so outages are immediately visible on the chart
    fail_x: list[datetime] = []
    fail_y: list[float] = []
    fail_text: list[str] = []
    for row in filtered:
        if row.get("is_up") == 0:
            dt = _parse_utc(str(row["checked_at"]))
            rt = row.get("response_time_ms")
            fail_x.append(dt)
            fail_y.append(float(rt) if rt is not None else 0.0)
            err = row.get("error_message") or row.get("error_type") or "Failed"
            fail_text.append(f"{dt.strftime('%Y-%m-%d %H:%M UTC')}<br>Failed: {err}")

    if fail_x:
        fig.add_trace(
            go.Scatter(
                x=fail_x,
                y=fail_y,
                name="Failed Check",
                mode="markers",
                marker={"color": "#EF4444", "size": 8, "symbol": "x"},
                text=fail_text,
                hovertemplate="%{text}<extra></extra>",
            )
        )

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, sans-serif", "color": "#A1A1AA", "size": 12},
        height=300,
        margin={"l": 12, "r": 12, "t": 28, "b": 12},
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0,
            "font": {"color": "#FAFAFA", "size": 11},
        },
        xaxis={
            "gridcolor": "#1E1E22",
            "zeroline": False,
            "tickformat": "%b %d\n%H:%M" if window != "24h" else "%H:%M",
        },
        yaxis={
            "title": "Response Time (ms)",
            "gridcolor": "#1E1E22",
            "zeroline": False,
            "rangemode": "tozero",
        },
    )
    return fig


def build_daily_uptime_heatmap(
    checks_30d: list[dict[str, object]],
    *,
    now: datetime | None = None,
) -> go.Figure:
    """Build a 30-day daily uptime heatmap from actual check_results (no fabricated data)."""
    ref_now = (now if now is not None else datetime.now(UTC)).date()
    days = [ref_now - timedelta(days=offset) for offset in range(29, -1, -1)]

    buckets: dict[str, list[dict[str, object]]] = {d.isoformat(): [] for d in days}
    for row in checks_30d:
        day_key = _parse_utc(str(row["checked_at"])).date().isoformat()
        if day_key in buckets:
            buckets[day_key].append(row)

    z_vals: list[float] = []
    hover_texts: list[str] = []
    x_labels: list[str] = []

    for d in days:
        key = d.isoformat()
        x_labels.append(d.strftime("%b %d"))
        day_rows = buckets[key]
        if not day_rows:
            z_vals.append(-1.0)
            hover_texts.append(f"{key}<br>No monitoring data recorded")
        else:
            total = len(day_rows)
            up = sum(1 for r in day_rows if r.get("is_up") == 1)
            pct = round((up / total) * 100.0, 2)
            z_vals.append(pct)
            hover_texts.append(f"{key}<br>Observed Uptime: {pct:.2f}%<br>Checks: {up}/{total} passed")

    colorscale = [
        [0.0, "#27272A"],     # -1 -> Missing / No data
        [0.01, "#EF4444"],    # 0% -> Down
        [0.95, "#F59E0B"],    # <95-99% -> Degraded
        [1.0, "#10B981"],     # 100% -> Operational
    ]

    fig = go.Figure(
        data=go.Heatmap(
            z=[z_vals],
            x=x_labels,
            y=["30d"],
            text=[hover_texts],
            hovertemplate="%{text}<extra></extra>",
            zmin=-1.0,
            zmax=100.0,
            colorscale=colorscale,
            showscale=False,
            xgap=4,
            ygap=4,
        )
    )
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        height=105,
        margin={"l": 10, "r": 10, "t": 10, "b": 28},
        xaxis={
            "tickfont": {"size": 10, "color": "#71717A"},
            "showgrid": False,
            "tickangle": 0,
            "nticks": 10,
        },
        yaxis={"showticklabels": False, "showgrid": False},
    )
    return fig
