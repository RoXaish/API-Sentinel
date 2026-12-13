<div align="center">

<img src="dashboard/assets/logo.svg" width="64" alt="API Sentinel logo" />

# API Sentinel

**Automated HTTP API monitoring with a decoupled, read-only observability dashboard.**

[Live Dashboard](https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/) · [Deployment Guide](docs/DEPLOYMENT.md) · [Security Audit](docs/SECURITY_AUDIT.md)

[![CI](https://github.com/RoXaish/API-Sentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/RoXaish/API-Sentinel/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)

</div>

## Overview

Free-tier backends sleep, cold-start slowly, and fail quietly. **API Sentinel** monitors my portfolio backend, [VelleLog](https://vellelog-1.onrender.com/health), and two public APIs on a best-effort 30-minute schedule. It records every check, tracks observed uptime, detects incidents, and serves the results through a read-only public dashboard.

The real problem it solves: after deploying a side project, there is usually no cheap, verifiable answer to *"is it still healthy?"* API Sentinel provides one without exposing monitoring credentials to the dashboard and without inventing data when the pipeline is unavailable.

> **Live:** <https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/>
> The Streamlit app sleeps after 12 hours of inactivity; the first visit wakes it in about 30 seconds.

## Core features

- **Scheduled checks** — GitHub Actions cron at `:07` and `:37` every hour (best-effort), plus manual dispatch.
- **Incident lifecycle** — a consecutive-failure state machine (`UP → DEGRADED → DOWN → recovery`) opens and closes incidents with durations.
- **Persistent history** — SQLite storage with 90-day retention, published as a validated snapshot to a dedicated `data` branch.
- **Discord notifications** — a deduplicated outbox with bounded retries; the webhook secret exists only in GitHub Actions.
- **Read-only dashboard** — Overview, Service Details, and Incident History across 24h/7d/30d windows, with explicit stale and missing-data handling.
- **No synthetic data in production** — remote mode renders only the published snapshot, with honest empty states.

## Screenshots

<p align="center">
  <img src="docs/screenshots/production/01-overview-desktop.png" alt="Overview dashboard showing three operational services, observed uptime, and response time history" width="880" />
</p>
<p align="center"><em>Overview — real production data: 3/3 services operational, 15/15 checks passed.</em></p>

<p align="center">
  <img src="docs/screenshots/production/03-service-details-vellelog.png" alt="VelleLog service details with latency and failure timeline" width="880" />
</p>
<p align="center"><em>Service Details — per-endpoint latency, sample coverage, and failure timeline.</em></p>

<p align="center">
  <img src="docs/screenshots/production/07-overview-mobile.png" alt="Mobile overview layout" width="260" />
</p>
<p align="center"><em>Mobile — responsive read-only layout (390 px viewport).</em></p>

## Architecture

The monitoring engine and the dashboard are intentionally decoupled. The engine writes a validated SQLite snapshot; the dashboard only reads it over HTTPS.

```mermaid
flowchart LR
    CRON["GitHub Actions cron<br/>7,37 * * * *"] --> MON["Monitor workflow"]
    MON --> CHECK["HTTP health checks"]
    CHECK --> ENGINE["State machine + incident logic"]
    ENGINE --> DB[("SQLite<br/>checks · states · incidents · outbox")]
    DB --> PUB["Validate + publish snapshot"]
    PUB --> DATA[("data branch<br/>sentinel.db")]
    MON --> NOTIFY["Discord outbox dispatch"]
    NOTIFY --> DISCORD["Discord webhook<br/>(Actions secret only)"]

    DATA -->|HTTPS read-only| DASH["Streamlit dashboard"]
    DASH --> VIEWER["Public viewer"]
    CHECK -.-> TARGETS["VelleLog · GitHub API · JSONPlaceholder"]
```

## Technology stack

| Layer | Tools |
| :-- | :-- |
| Monitoring engine | Python 3.12, `requests`, `PyYAML` |
| Persistence | SQLite (standard library), validated snapshot publishing |
| Dashboard | Streamlit, Plotly, Pandas |
| Automation | GitHub Actions (CI + scheduled monitor) |
| Notifications | Discord webhooks via a deduplicated outbox |
| Hosting | Streamlit Community Cloud, GitHub `data` branch, Render (monitored service) |

## How monitoring works

1. The monitor workflow restores `sentinel.db` from the `data` branch and validates it.
2. Enabled endpoints are checked with per-endpoint timeouts and expected status codes.
3. Results, endpoint state, and any incident transitions are persisted.
4. A consistent snapshot is built with the SQLite backup API, validated, and pushed to `data`.
5. Pending Discord notifications are dispatched only after persistence succeeds.
6. Delivery statuses are published in a second snapshot when they change.

## Incident detection and recovery

- Each endpoint has a **failure threshold** (default `2`), so a single Render cold-start miss does not open an incident.
- Consecutive failures move `UP → DEGRADED → DOWN`; the threshold crossing opens one `OPEN` incident.
- The next successful check closes the incident, records recovery time, and emits one recovery event.
- Repeated failures while already `DOWN` do not create duplicate incidents or alerts.
- Endpoint outages do **not** fail the workflow; infrastructure and persistence failures do.

## Data persistence

- `main` holds source, tests, workflows, and docs.
- `data` is a dedicated orphan branch containing only `sentinel.db`, updated by fast-forward (never force-pushed by automation).
- The dashboard downloads the snapshot with a bounded size/time limit, checks the SQLite header, and runs `integrity_check` before rendering.
- Snapshots contain no webhook URLs, tokens, request headers, or response bodies.

## Local installation

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate

pip install -r requirements-dev.txt
pip install -e .

cp .env.example .env          # Windows: copy .env.example .env
python -m api_sentinel.runner --init-db
python -m api_sentinel.runner          # run one monitoring cycle
streamlit run dashboard/app.py         # local dashboard
```

## Configuration

- **Endpoints:** edit `config/endpoints.yaml` (IDs, URLs, expected statuses, timeouts, failure thresholds, retention).
- **Environment:** see `.env.example` for `API_SENTINEL_CONFIG`, `API_SENTINEL_DB`, and log level.
- **Dashboard modes:** `local`, `demo`, or `remote` via `API_SENTINEL_DASHBOARD_MODE`. Production uses `remote` with the snapshot URL.
- **Secrets:** `DISCORD_WEBHOOK_URL` is a GitHub Actions secret and must never be added to the dashboard.

## Testing

```bash
python -m pytest --cov=api_sentinel --cov=dashboard --cov-report=term-missing
```

- **82 tests passing**
- **91% statement coverage**
- CI runs the suite on every push and pull request to `main`.

## Security

- The dashboard is read-only: SQLite is opened read-only and there is no URL input or check trigger.
- The notification secret is isolated to the monitor workflow.
- Remote snapshots are HTTPS-only, size-capped, header-validated, and integrity-checked.
- See [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) for the full review.

## Free-tier limitations

- **Best-effort scheduling:** GitHub may delay or drop scheduled runs; the workflow is not guaranteed 24/7.
- **Observed, not guaranteed:** uptime is calculated from sampled checks (~30-minute cadence). Gaps mean missing monitoring intervals, not downtime.
- **Cold starts:** Render free instances spin down; responses up to ~42 s have been observed and are tolerated by the 50 s timeout.
- **Dashboard sleep:** Streamlit Community Cloud sleeps after 12 hours without traffic; the first visit wakes it.
- **Alert delivery:** Discord is configured, but production delivery has not yet been exercised because no incidents have occurred.

## Documentation

- [Deployment and operations guide](docs/DEPLOYMENT.md)
- [Security audit](docs/SECURITY_AUDIT.md)
- [LinkedIn publication assets](docs/LINKEDIN_ASSETS.md)
- [Portfolio and resume content](docs/PORTFOLIO.md)
- [Project plan and architecture](PROJECT_PLAN.md)

## Future improvements

- Per-endpoint alert routing and reminder cadence for long-running incidents.
- Optional response-time budgets with trend-based degradation warnings.
- Longer retention with rollup tables if snapshot size becomes a constraint.

## Project 52 — Week 01/52

Built as the Week 01 project of **Project 52**, a one-project-per-week engineering challenge. The goal is a real, deployed, observable system rather than a local demo.

## License

[MIT](LICENSE) © 2026 Saish Pauskar
