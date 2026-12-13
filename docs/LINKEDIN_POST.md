# LinkedIn Announcement

Ready-to-publish text for the API Sentinel launch. Approximately 220 words.

---

Most portfolio projects stop at the demo. I wanted to know whether mine stayed healthy after deployment.

That question became **API Sentinel**, Project 52 — Week 01/52: a small monitoring service for my VelleLog backend on Render.

API Sentinel runs automated health checks on a best-effort 30-minute GitHub Actions schedule. Each check records status, latency, and observed uptime in SQLite, and every validated snapshot is published to a dedicated data branch. A consecutive-failure state machine separates a single cold-start miss from a real outage, opens and closes incidents with recovery durations, and queues Discord alerts through a deduplicated outbox.

The monitoring engine and dashboard are deliberately decoupled: the engine writes a validated SQLite snapshot, and the public Streamlit dashboard only reads it. Overview, service details, and incident history are available across 24h/7d/30d windows, with explicit stale and missing-data handling, so observed uptime is never presented as guaranteed availability.

Built with Python, Streamlit, SQLite, Plotly, GitHub Actions, and Discord webhooks. The test suite currently has 82 passing tests and 91% coverage.

Live dashboard: https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/
Source: https://github.com/RoXaish/API-Sentinel

I came away with a better understanding of backend reliability: cold starts, idempotent persistence, failure thresholds, and why monitoring should be separated from presentation. Discord notifications are configured; delivery will be exercised when an incident occurs.

#APIMonitoring #BackendEngineering #Python #GitHubActions #Observability
