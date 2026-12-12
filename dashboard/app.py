"""API Sentinel — Public Read-Only Observability Dashboard."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st

_ROOT_DIR = Path(__file__).resolve().parent.parent
for _import_path in (str(_ROOT_DIR), str(_ROOT_DIR / "src")):
    if _import_path not in sys.path:
        sys.path.insert(0, _import_path)

from dashboard.components import (  # noqa: E402
    render_brand_header_html,
    render_global_banner_html,
    render_html,
)
from dashboard.data_access import get_dashboard_snapshot  # noqa: E402
from dashboard.views import (  # noqa: E402
    render_incident_history_view,
    render_overview_view,
    render_service_details_view,
)

_SECRET_ENV_KEYS = (
    "API_SENTINEL_DASHBOARD_MODE",
    "API_SENTINEL_SNAPSHOT_URL",
    "API_SENTINEL_REPO_URL",
    "API_SENTINEL_DB",
    "API_SENTINEL_DEMO_DB",
)

_DASHBOARD_DIR = Path(__file__).resolve().parent
_FAVICON_PATH = _DASHBOARD_DIR / "assets" / "favicon.svg"
_STYLES_PATH = _DASHBOARD_DIR / "styles.css"


def _apply_streamlit_secrets() -> None:
    """Map an allowlist of public runtime settings from st.secrets into env vars."""
    try:
        secrets = st.secrets
    except Exception:
        return
    for key in _SECRET_ENV_KEYS:
        if os.getenv(key):
            continue
        try:
            value = secrets[key]
        except Exception:
            continue
        if isinstance(value, str) and value.strip():
            os.environ[key] = value.strip()


def _inject_styles() -> None:
    if _STYLES_PATH.is_file():
        css = _STYLES_PATH.read_text(encoding="utf-8")
        st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def main() -> None:
    _apply_streamlit_secrets()
    page_icon = str(_FAVICON_PATH) if _FAVICON_PATH.is_file() else None
    st.set_page_config(
        page_title="API Sentinel · API Monitoring & Observability",
        page_icon=page_icon,
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    _inject_styles()

    _view_map = {
        "overview": "Overview",
        "service-details": "Service Details",
        "incidents": "Incident History",
    }
    _qp_view = st.query_params.get("view")
    if "active_view" not in st.session_state and _qp_view in _view_map:
        st.session_state["active_view"] = _view_map[_qp_view]
    _qp_window = st.query_params.get("window")
    if "time_window" not in st.session_state and _qp_window in ("24h", "7d", "30d"):
        st.session_state["time_window"] = _qp_window

    if "active_view" not in st.session_state:
        st.session_state["active_view"] = "Overview"

    with st.spinner("Loading monitoring snapshot..."):
        snapshot = get_dashboard_snapshot()

    repo_url = os.getenv("API_SENTINEL_REPO_URL", "").strip() or None
    render_html(render_brand_header_html(snapshot, repo_url=repo_url))

    # Navigation & global controls
    nav_col, range_col, refresh_col = st.columns([5, 2, 1.3])
    with nav_col:
        active_view = st.radio(
            "Navigation",
            options=["Overview", "Service Details", "Incident History"],
            horizontal=True,
            key="active_view",
            label_visibility="collapsed",
        )
    with range_col:
        window = st.radio(
            "Time Range",
            options=["24h", "7d", "30d"],
            horizontal=True,
            key="time_window",
            label_visibility="collapsed",
        )
    with refresh_col:
        if st.button("Refresh Data", width="stretch"):
            st.cache_data.clear()
            st.rerun()

    render_html(render_global_banner_html(snapshot))

    if active_view == "Overview":
        render_overview_view(snapshot, window)
    elif active_view == "Service Details":
        render_service_details_view(snapshot, window)
    else:
        render_incident_history_view(snapshot, window)

    render_html(
        """
        <div class="footer-note">
          <span>API Sentinel · Read-Only Observability Dashboard (30-minute sampled telemetry)</span>
          <span>Observed uptime &amp; incident durations reflect sampled intervals, not continuous SLAs.</span>
        </div>
        """
    )


if __name__ == "__main__":
    main()
