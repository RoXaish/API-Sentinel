# API Sentinel — Portfolio and Resume Content

## Project description (portfolio)

API Sentinel is a lightweight API monitoring and observability service for free-tier deployments. It checks a portfolio backend (VelleLog on Render) and two public APIs on a best-effort 30-minute GitHub Actions schedule, persists 90 days of SQLite telemetry, detects incidents with a consecutive-failure state machine, and publishes a validated snapshot to a dedicated `data` branch. A decoupled, read-only Streamlit dashboard presents Overview, Service Details, and Incident History views with 24h/7d/30d filters and explicit stale or missing-data handling.

## Resume bullet points

- Built **API Sentinel**, a Python monitoring service that checks three production HTTP endpoints on a scheduled GitHub Actions workflow, persists 90 days of SQLite telemetry, and publishes integrity-validated snapshots to a dedicated data branch.
- Designed a consecutive-failure state machine and deduplicated notification outbox that open and close incidents with recovery durations while preventing duplicate Discord alerts.
- Delivered a read-only Streamlit/Plotly dashboard with 24h/7d/30d observed-uptime metrics and stale/gap handling; maintained **82 passing tests at 91% coverage** with CI on every push.

## LinkedIn Projects section

**API Sentinel** — Automated API monitoring and read-only observability. Python, Streamlit, SQLite, Plotly, GitHub Actions, Discord webhooks. Built a scheduled monitoring engine that tracks a Render-hosted backend, detects incidents via failure thresholds, persists validated history, and serves a public read-only dashboard. 82 tests, 91% coverage. [Live](https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/) · [Code](https://github.com/RoXaish/API-Sentinel)

## Skills demonstrated

- **Backend engineering:** HTTP health checking, timeout/expected-status handling, consecutive-failure state machines, incident lifecycle.
- **Data persistence:** SQLite schema design, retention pruning, consistent snapshot publishing, integrity validation.
- **Reliability:** idempotent run keys, deduplicated outbox, bounded retries, failure-threshold and cold-start tolerance.
- **Automation:** GitHub Actions cron and manual dispatch, concurrency control, data-branch publishing.
- **Frontend/observability:** Streamlit, Plotly, responsive dark UI, read-only data access, empty/stale/error states.
- **Security:** secret isolation, read-only dashboard, HTTPS-only size-capped snapshot download.
- **Testing:** Pytest unit/integration suite with coverage reporting and CI.

## Links

- GitHub: <https://github.com/RoXaish/API-Sentinel>
- Live dashboard: <https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/>
- Deployment guide: <https://github.com/RoXaish/API-Sentinel/blob/main/docs/DEPLOYMENT.md>

## Interview explanation

**Problem.** After deploying my VelleLog backend on a free Render tier, I had no cheap way to know whether the service stayed healthy. Cold starts and silent outages were invisible, and most uptime tools are paid or require giving the dashboard access to credentials.

**Architecture.** The system is split into two independent parts. A GitHub Actions monitor runs every 30 minutes, performs HTTP checks, and writes results, endpoint state, incidents, and notification events into SQLite. A validated snapshot is published to a dedicated `data` branch. The public Streamlit dashboard downloads that snapshot over HTTPS and renders it read-only; it never receives the Discord secret and never triggers checks.

**Challenges.** The main challenges were distinguishing a genuine outage from a Render cold start, and keeping persistence reliable on a free scheduler. I solved the first with per-endpoint failure thresholds and a state machine (`UP → DEGRADED → DOWN → recovery`), and the second with idempotent run keys, a deduplicated outbox, integrity-checked snapshots, and fast-forward-only publishing. I also had to treat missing monitoring intervals as gaps, not downtime, so observed uptime is never overstated.

**Solution and result.** The deployed system has accumulated multiple successful runs and checks with zero fabricated data, passes 82 tests at 91% coverage, and exposes a clear read-only dashboard. Discord is configured but delivery is intentionally described as unexercised until a real incident occurs.
