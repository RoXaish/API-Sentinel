# API Sentinel — Project Plan (Week 01 / Project 52)

## 1. Project Objective and Scope

**Objective:** Build **API Sentinel**, a zero-cost, automated HTTP API monitoring, incident-tracking, and observability tool for Week 01 of the Project 52 portfolio initiative. It monitors configured public HTTP endpoints on a 30-minute cadence, persists historical telemetry in SQLite via GitHub Actions, sends Discord alerts on confirmed outages and recoveries, and exposes a public, read-only Streamlit dashboard.

### In Scope (MVP)
- Declarative YAML configuration for public HTTP/HTTPS endpoints (expected status codes, timeouts, failure thresholds).
- Automated checks every 30 minutes via GitHub Actions (`schedule`) plus manual triggers (`workflow_dispatch`).
- Persistent SQLite history stored on a dedicated `data` Git branch, retaining at least 30 days of check data (default 90-day retention).
- Incident lifecycle tracking (consecutive failure confirmation, recovery detection, downtime duration) and deduplicated Discord webhook alerts.
- Read-only Streamlit dashboard deployed on Streamlit Community Cloud displaying current service status, observed uptime (24h, 7d, 30d), latency charts, uptime timelines, incident history, and data freshness/staleness indicators.
- Real-world primary monitoring target placeholder for the **VelleLog** backend on Render, tuned for free-tier cold starts.

### Out of Scope (Non-Goals)
- Authentication, multi-tenancy, or user-submitted dynamic URLs (prevents SSRF and unnecessary complexity).
- Sub-minute or guaranteed continuous SLA monitoring.
- Keep-alive pinging designed to prevent Render free-tier spin-down.
- Heavy infrastructure (Docker, Redis, Celery, Kubernetes, external databases, or paid tiers).

---

## 2. Finalized MVP Requirements

| ID | Requirement | Target Behavior |
| :--- | :--- | :--- |
| **R1** | Declarative endpoint config | Load multiple public HTTP endpoints from `config/endpoints.yaml` with per-endpoint method, expected status codes, timeout, and failure threshold. |
| **R2** | Automated & manual checks | Run every 30 minutes via GitHub Actions cron and support on-demand `workflow_dispatch`. |
| **R3** | Telemetry persistence | Record UTC timestamps, endpoint IDs, HTTP status codes, response time (ms), boolean health status, and sanitized error summaries. |
| **R4** | Custom expectations | Support configurable `expected_statuses` (e.g., `[200, 204]`) and `timeout_seconds` per endpoint (defaulting cleanly for cold starts). |
| **R5** | Windowed metrics | Compute observed uptime (%) and latency statistics (avg, p95, min/max) over 24h, 7d, and 30d windows. |
| **R6** | Consecutive failure threshold | Confirm downtime only after $N$ consecutive failed checks (default `2`, configurable per endpoint). |
| **R7** | Recovery & incident history | Detect transition back to healthy, close active incident, compute duration, and preserve full incident log. |
| **R8** | Deduplicated Discord alerts | Send one alert when downtime is confirmed and one alert upon recovery; never repeat alerts on ongoing outages. |
| **R9** | Persistent snapshot storage | Persist SQLite database (`sentinel.db`) in a dedicated `data` branch without polluting `main` commit history. |
| **R10** | Independent read-only UI | Streamlit dashboard fetches `sentinel.db` independently of the monitoring runner and never triggers HTTP checks. |
| **R11** | Observability views | Display production-grade dark UI with overview KPIs, service health table, uptime heatmap/strip, interactive latency charts, service details, incident timeline, and last successful run timestamp. |
| **R12** | Staleness & gap clarity | Visually separate missing/stale monitoring runs (missed GitHub Actions ticks) from confirmed endpoint downtime. |

---

## 3. Technology Stack and Justification

| Component | Choice | Justification |
| :--- | :--- | :--- |
| **Language** | Python 3.12 | Modern typing, `datetime.UTC`, standard library `sqlite3`, fast CI setup. |
| **HTTP Client** | `requests` | Reliable timeout handling, explicit status/exception separation, zero boilerplate. |
| **Config Parsing** | `PyYAML` | Human-readable declarative endpoint configuration with straightforward schema validation. |
| **Storage** | `SQLite` (bundled) | Zero-cost, serverless single-file RDBMS; easy to snapshot in Git and query from Streamlit. |
| **Data Processing** | `pandas` | Concise windowed aggregations (24h/7d/30d), percentile calculations, and time-series framing. |
| **Visualization** | `plotly` | Interactive latency line charts and timeline visualizations with native `None`/gap handling. |
| **Dashboard UI** | `Streamlit` | Rapid read-only observability UI with `@st.cache_data` and free Streamlit Community Cloud hosting. |
| **Testing** | `pytest` | Clean unit/integration tests with `monkeypatch`/mocking and in-memory or temp-file SQLite fixtures. |
| **Scheduler / CI** | GitHub Actions | Free cron + manual execution, built-in secrets, concurrency controls, and direct Git push to `data` branch. |
| **Alerting** | Discord Webhooks | Zero-cost JSON POST notifications with rich embeds and no bot hosting required. |

---

## 4. System Architecture Diagram

```mermaid
flowchart TD
    subgraph Config["Repository (main branch)"]
        YAML["config/endpoints.yaml"]
        Code["Monitor & Dashboard Source Code"]
        Tests["Pytest Suite"]
    end

    subgraph Runner["GitHub Actions (Every 30m + Manual)"]
        GHA["Monitor Workflow\n(concurrency serialized)"]
        Monitor["Python Monitor CLI\n(requests + PyYAML)"]
        Notifier["Discord Webhook Client"]
    end

    subgraph Persistence["Repository (data branch)"]
        DB["sentinel.db\n(SQLite Snapshot)"]
    end

    subgraph Targets["Monitored Public APIs"]
        VelleLog["VelleLog Backend (Render)\n(Placeholder Health URL)"]
        OtherAPI["Additional Public Endpoints"]
    end

    subgraph External["Alerting & Presentation"]
        Discord["Discord Channel"]
        Cloud["Streamlit Community Cloud\n(Read-Only Dashboard)"]
        Visitor["Public User / Reviewer"]
    end

    YAML --> Monitor
    GHA -->|"1. Checkout data branch\n& pull sentinel.db"| DB
    Monitor -->|"2. HTTP GET/HEAD\n(configured timeout)"| VelleLog
    Monitor -->|"2. HTTP GET/HEAD"| OtherAPI
    Monitor -->|"3. Write checks, state,\nincidents & prune >90d"| DB
    Monitor -->|"4. On DOWN/RECOVERY\ntransition"| Notifier
    Notifier -->|"POST embed\n(via Secret URL)"| Discord
    GHA -->|"5. Commit & push\nsentinel.db"| DB

    Code --> Cloud
    DB -.->|"HTTPS fetch raw snapshot\n(cached TTL 5m, read-only)" .-> Cloud
    Visitor -->|"View metrics & incidents"| Cloud
```

---

## 5. Proposed Folder Structure

```text
API-Sentinel/
├── .github/
│   └── workflows/
│       ├── monitor.yml          # Scheduled (7,37 * * * *) + manual monitoring workflow
│       └── ci.yml               # Pytest & lint/validation on PRs and pushes to main
├── config/
│   └── endpoints.yaml           # Declarative list of monitored public endpoints
├── src/
│   └── api_sentinel/
│       ├── __init__.py
│       ├── config.py            # YAML loader & strict schema/URL validation
│       ├── db.py                # SQLite schema init, migrations, queries, retention pruning
│       ├── checker.py           # HTTP execution, timing, and error sanitization
│       ├── state_machine.py     # Consecutive failure, downtime, and recovery transitions
│       ├── notifier.py          # Discord webhook payload builder & non-fatal sender
│       ├── metrics.py           # 24h/7d/30d observed uptime, p95 latency, gap & staleness logic
│       └── runner.py            # CLI entrypoint orchestrating a full monitoring cycle
├── .streamlit/
│   └── config.toml              # Dark SaaS theme tokens (Linear/Vercel/Better Stack palette)
├── dashboard/
│   ├── app.py                   # Read-only Streamlit dashboard (Overview, Service Details, Incidents)
│   ├── components.py            # Reusable HTML/Plotly UI components (KPI cards, heatmaps, badges)
│   └── styles.css               # Maintainable CSS design system & responsive grid rules
├── tests/
│   ├── conftest.py
│   ├── test_config.py
│   ├── test_checker.py
│   ├── test_state_machine.py
│   ├── test_notifier.py
│   ├── test_metrics.py
│   └── test_runner_integration.py
├── .gitignore                   # Ignore local .venv, *.db, __pycache__, .env
├── pyproject.toml               # Python 3.12 metadata, pytest config
├── requirements.txt             # Runtime & dashboard dependencies for Streamlit Cloud + CI
├── README.md                    # Setup, architecture notes, and documented limitations
└── PROJECT_PLAN.md              # This planning document
```

---

## 6. SQLite Schema, Relationships, Constraints, and Indexes

All timestamps are stored as ISO-8601 UTC strings (`YYYY-MM-DDTHH:MM:SSZ`) for deterministic sorting and readability. Foreign keys are enforced on every connection (`PRAGMA foreign_keys = ON;`).

```mermaid
erDiagram
    endpoints ||--o{ check_results : has
    endpoints ||--|| endpoint_state : tracks
    endpoints ||--o{ incidents : records
    monitor_runs ||--o{ check_results : produces
    incidents ||--o| endpoint_state : "active_incident_id"

    endpoints {
        TEXT id PK
        TEXT name
        TEXT url
        TEXT method
        TEXT expected_statuses
        INTEGER timeout_seconds
        INTEGER failure_threshold
        INTEGER enabled
        TEXT updated_at
    }

    monitor_runs {
        INTEGER id PK
        TEXT started_at
        TEXT finished_at
        TEXT trigger_source
        TEXT status
        INTEGER endpoints_checked
        TEXT notes
    }

    check_results {
        INTEGER id PK
        INTEGER run_id FK
        TEXT endpoint_id FK
        TEXT checked_at
        INTEGER status_code
        REAL response_time_ms
        INTEGER is_up
        TEXT error_type
        TEXT error_message
    }

    endpoint_state {
        TEXT endpoint_id PK
        TEXT current_status
        INTEGER consecutive_failures
        TEXT first_failure_at
        TEXT last_checked_at
        INTEGER last_status_code
        REAL last_response_time_ms
        INTEGER active_incident_id FK
        TEXT updated_at
    }

    incidents {
        INTEGER id PK
        TEXT endpoint_id FK
        TEXT started_at
        TEXT confirmed_at
        TEXT resolved_at
        INTEGER duration_seconds
        INTEGER failure_count
        TEXT last_error_summary
        INTEGER down_notified
        INTEGER recovery_notified
        TEXT status
    }
```

### DDL Definition

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS endpoints (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'GET' CHECK (method IN ('GET', 'HEAD')),
    expected_statuses TEXT NOT NULL, -- JSON array, e.g. "[200]"
    timeout_seconds INTEGER NOT NULL CHECK (timeout_seconds BETWEEN 1 AND 120),
    failure_threshold INTEGER NOT NULL DEFAULT 2 CHECK (failure_threshold >= 1),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monitor_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_key TEXT UNIQUE,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    trigger_source TEXT NOT NULL CHECK (trigger_source IN ('schedule', 'workflow_dispatch', 'local')),
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'PARTIAL_ERROR', 'FAILED')),
    endpoints_checked INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS check_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES monitor_runs(id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    status_code INTEGER,
    response_time_ms REAL CHECK (response_time_ms IS NULL OR response_time_ms >= 0),
    is_up INTEGER NOT NULL CHECK (is_up IN (0, 1)),
    error_type TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    confirmed_at TEXT NOT NULL,
    resolved_at TEXT,
    duration_seconds INTEGER CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
    failure_count INTEGER NOT NULL DEFAULT 1 CHECK (failure_count >= 1),
    last_status_code INTEGER,
    last_error_summary TEXT,
    down_notified INTEGER NOT NULL DEFAULT 0 CHECK (down_notified IN (0, 1)),
    recovery_notified INTEGER NOT NULL DEFAULT 0 CHECK (recovery_notified IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'RESOLVED'))
);

CREATE TABLE IF NOT EXISTS endpoint_state (
    endpoint_id TEXT PRIMARY KEY REFERENCES endpoints(id) ON DELETE CASCADE,
    current_status TEXT NOT NULL CHECK (current_status IN ('UNKNOWN', 'UP', 'DEGRADED', 'DOWN')),
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    first_failure_at TEXT,
    last_checked_at TEXT,
    last_status_code INTEGER,
    last_response_time_ms REAL,
    active_incident_id INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL
);

-- Indexes for fast windowed dashboard queries and retention pruning
CREATE INDEX IF NOT EXISTS idx_check_results_endpoint_time
    ON check_results(endpoint_id, checked_at DESC);

CREATE INDEX IF NOT EXISTS idx_check_results_time
    ON check_results(checked_at);

CREATE INDEX IF NOT EXISTS idx_incidents_endpoint_status
    ON incidents(endpoint_id, status, confirmed_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_incident_per_endpoint
    ON incidents(endpoint_id) WHERE status = 'OPEN';

CREATE TABLE IF NOT EXISTS notification_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES endpoints(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN ('DOWNTIME', 'RECOVERY')),
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'FAILED')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_attempt_at TEXT,
    next_retry_at TEXT,
    last_error TEXT,
    UNIQUE(incident_id, event_type)
);

CREATE INDEX IF NOT EXISTS idx_monitor_runs_finished
    ON monitor_runs(finished_at DESC);

CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending
    ON notification_outbox(status, next_retry_at, created_at);
```

### Schema Notes
- `endpoints` is synced from `config/endpoints.yaml` on each monitor run (upserted; disabled or removed endpoints stay queryable for historical attribution unless explicitly deleted, with `enabled = 0` when removed from active config).
- `incidents` enforces `idx_one_open_incident_per_endpoint` (a SQLite partial unique index on `endpoint_id` where `status = 'OPEN'`) to guarantee at most one active incident per endpoint.
- Retention pruning deletes `check_results` older than `RETENTION_DAYS` (default `90`, always $\ge 30$) and orphaned `monitor_runs` older than `RETENTION_DAYS`, followed by conditional `VACUUM` if free pages accumulate.

---

## 7. Example YAML Endpoint Configuration

`config/endpoints.yaml` defines only explicitly authorized public endpoints:

```yaml
settings:
  check_interval_minutes: 30
  retention_days: 90
  stale_threshold_minutes: 75

endpoints:
  - id: vellelog-backend
    name: "VelleLog Backend API (Render)"
    # PLACEHOLDER: Replace with the verified public VelleLog health endpoint URL before enabling in production.
    url: "https://REPLACE_WITH_VELLELOG_RENDER_HOST.onrender.com/REPLACE_WITH_HEALTH_PATH"
    method: GET
    expected_statuses: [200]
    # Render free-tier services spin down after ~15m inactivity and may take 30-50s to cold-start.
    timeout_seconds: 50
    failure_threshold: 2
    enabled: false # Flip to true once the verified VelleLog URL is configured

  - id: github-api-zen
    name: "GitHub Public API (Reference Target)"
    url: "https://api.github.com/zen"
    method: GET
    expected_statuses: [200]
    timeout_seconds: 10
    failure_threshold: 2
    enabled: true

  - id: httpbin-status-200
    name: "HTTPBin Health Reference"
    url: "https://httpbin.org/status/200"
    method: GET
    expected_statuses: [200]
    timeout_seconds: 15
    failure_threshold: 2
    enabled: true
```

### Design Notes for VelleLog on Render
- **Cold-start tolerance:** `timeout_seconds: 50` absorbs typical Render free-tier wake-up latency without false positives, while `failure_threshold: 2` ensures transient cold-start timeouts do not immediately trigger a downtime incident.
- **Not a keep-alive:** A 30-minute check interval exceeds Render's 15-minute inactivity spin-down window, so checks observe real cold-start behavior instead of artificially keeping the instance warm.

---

## 8. Monitoring Execution Flow

1. **Startup & Config Validation**
   - Read `config/endpoints.yaml`; validate required fields, `http`/`https` schemes, non-private hosts, valid methods (`GET`/`HEAD`), and `timeout_seconds` bounds (`1`–`120`).
2. **Database Initialization & Sync**
   - Connect to `sentinel.db` with `PRAGMA foreign_keys = ON;`.
   - Create tables/indexes if missing (`CREATE TABLE IF NOT EXISTS`).
   - Upsert active endpoints from YAML into `endpoints` (marking endpoints absent from YAML as `enabled = 0`) and ensure an `endpoint_state` row exists for each active endpoint.
3. **Create Run Record**
   - Insert a `monitor_runs` row with `status = 'RUNNING'` and `started_at = utc_now()`.
4. **Execute Endpoint Checks**
   - For each `enabled` endpoint:
     - Send `requests.get(url, timeout=timeout_seconds, allow_redirects=False, headers={"User-Agent": "API-Sentinel/1.0"})` (automatic redirects disabled to reduce SSRF/redirect-target risk).
     - Measure elapsed duration using `time.perf_counter()`.
     - Classify `is_up = 1` if `status_code in expected_statuses`, else `0`.
     - Catch `Timeout`, `ConnectionError`, `RequestException` and sanitize error messages (exception type + brief safe description; **never** store response bodies, headers, or query strings).
5. **Persist Telemetry & Evaluate State Machine (Transactional)**
   - Inside a SQLite transaction per endpoint (or single batch transaction):
     - Insert into `check_results`.
     - Update `endpoint_state` and create/update/resolve `incidents`.
     - Queue any transition events (`DOWN_CONFIRMED` or `RECOVERED`).
   - Commit the SQLite transaction **before** sending Discord notifications so alert delivery failures never discard monitoring results.
6. **Dispatch Discord Notifications (Best-Effort, Non-Fatal)**
   - If `DISCORD_WEBHOOK_URL` is configured:
     - Send embed for each `DOWN_CONFIRMED` / `RECOVERED` event with short retry on HTTP 429/5xx.
     - On success, update `incidents.down_notified = 1` or `incidents.recovery_notified = 1`.
     - On failure, log sanitized warning and mark `monitor_runs.notes` without failing/rolling back check persistence.
7. **Prune & Finalize Run**
   - Delete `check_results` and old `monitor_runs` older than `retention_days` (minimum 30 days).
   - Update `monitor_runs` (`finished_at`, `endpoints_checked`, `status = 'SUCCESS'` or `'PARTIAL_ERROR'`).

---

## 9. Downtime, Recovery, and Notification Logic

### State Machine

```mermaid
stateDiagram-v2
    [*] --> UNKNOWN
    UNKNOWN --> UP : Check passes
    UNKNOWN --> DEGRADED : Check fails (failures < threshold)
    UNKNOWN --> DOWN : Check fails (threshold == 1)

    UP --> UP : Check passes
    UP --> DEGRADED : Check fails (failures < threshold)
    UP --> DOWN : Check fails (threshold == 1)

    DEGRADED --> UP : Check passes (reset failures = 0)
    DEGRADED --> DEGRADED : Check fails (failures < threshold)
    DEGRADED --> DOWN : Check fails (failures >= threshold)\n[Open Incident + Notify DOWN]

    DOWN --> DOWN : Check fails (increment incident failure_count)\n[No duplicate alert]
    DOWN --> UP : Check passes\n[Resolve Incident + Notify RECOVERY]
```

### Transition Rules
- **First failure (`consecutive_failures = 1`, `threshold = 2`):** State becomes `DEGRADED`. No incident is opened and no Discord alert is sent. Record the failure timestamp in memory/state or infer `started_at` from the start of the consecutive failure streak (querying the latest consecutive failure start or storing `first_failure_at` / using `checked_at` of failure #1). *Implementation detail:* Storing `first_failure_at` in `endpoint_state` (or deriving from recent `check_results`) lets `incidents.started_at` reflect the actual start of the outage while `confirmed_at` reflects when threshold was reached.
- **Confirmed downtime (`consecutive_failures >= failure_threshold`):**
  - If no `OPEN` incident exists, insert an `OPEN` incident (`down_notified = 0`) and transition `current_status = 'DOWN'`.
  - Send **Downtime Alert** to Discord (`Endpoint Name`, `Confirmed At UTC`, `Consecutive Failures`, `Last Status / Error`).
- **Ongoing outage (`current_status == 'DOWN'` and check fails):**
  - Increment `endpoint_state.consecutive_failures` and `incidents.failure_count`, update `last_error_summary`.
  - **Do not** send another Discord notification (prevents alert fatigue).
- **Recovery (`current_status == 'DOWN'` and check passes):**
  - Transition `current_status = 'UP'`, reset `consecutive_failures = 0`, clear `active_incident_id`.
  - Update the `OPEN` incident to `RESOLVED`, set `resolved_at = checked_at`, `duration_seconds = resolved_at - started_at`.
  - Send **Recovery Alert** to Discord (`Endpoint Name`, `Recovered At UTC`, `Total Duration`, `Failed Checks`).
- **Transient recovery (`current_status == 'DEGRADED'` and check passes):**
  - Reset `consecutive_failures = 0`, transition to `UP`. No incident created, no alert sent.

---

## 10. Observed Uptime Calculation and Missing-Data Handling

### Metric Definitions (24h, 7d, 30d Windows)
For a given window $W \in \{24\text{h}, 7\text{d}, 30\text{d}\}$ ending at `now_utc`:

- **Recorded Checks ($N_{\text{rec}}$):** Count of `check_results` for the endpoint where `checked_at >= now_utc - W`.
- **Expected Checks ($N_{\text{exp}}$):** $\lfloor \text{window\_minutes} / \text{check\_interval\_minutes} \rfloor$ (i.e., `48` for 24h, `336` for 7d, `1440` for 30d at a 30-minute cadence).
- **Observed Uptime (%):**
  $$\text{Observed Uptime} = \begin{cases} \frac{N_{\text{up}}}{N_{\text{rec}}} \times 100 & \text{if } N_{\text{rec}} > 0 \\ \text{N/A (No Data)} & \text{if } N_{\text{rec}} = 0 \end{cases}$$
- **Sample Coverage (%):** $\min\left(100, \frac{N_{\text{rec}}}{N_{\text{exp}}} \times 100\right)$, displayed alongside observed uptime so viewers know how complete the sample is (e.g., during the first 7 days of deployment or after CI outages).
- **Response Time Stats:** Calculated on `response_time_ms` for `is_up = 1` (or all timed responses, clearly labeled): Mean, Median (p50), p95, Min, Max.

### Missing Data vs. Service Downtime Distinction
1. **Global Monitor Staleness Banner:**
   - Query `MAX(finished_at)` from `monitor_runs` where `status IN ('SUCCESS', 'PARTIAL_ERROR')`.
   - If age exceeds `stale_threshold_minutes` (default `75` min = `2 * 30m + 15m` GitHub Actions cron jitter buffer), display a prominent warning banner: *"Monitoring data is stale (last run X minutes ago). Current endpoint health cannot be verified."*
   - Never flip endpoint cards to `DOWN` solely because the monitor hasn't run.
2. **Chart & Timeline Gap Rendering:**
   - When plotting time-series points sorted by `checked_at`, any interval between consecutive checks $> 75$ minutes causes a synthetic `None`/`NaN` break inserted into the Plotly trace (`connectgaps=False`) and renders a neutral **"No Data / Missed Check"** segment in the uptime status strip—never interpolated as green (`UP`) or red (`DOWN`).
3. **Honest Terminology:**
   - UI labels and README explicitly state **"Observed Uptime (30m sampled)"** rather than claiming continuous availability SLAs.

---

## 11. GitHub Actions Scheduling and Persistence Strategy

### Workflow Architecture (`.github/workflows/monitor.yml`)
- **Triggers:**
  - `schedule: - cron: "7,37 * * * *"` (offset from `:00`/`:30` to avoid peak GitHub Actions scheduling congestion)
  - `workflow_dispatch:` (allows manual execution from GitHub UI)
- **Concurrency Guard:**
  ```yaml
  concurrency:
    group: api-sentinel-monitor
    cancel-in-progress: false
  ```
  `cancel-in-progress: false` prevents overlapping execution mid-database-write. Note: GitHub Actions keeps at most one pending run per concurrency group and drops additional queued runs, so concurrency does **not** guarantee every queued run executes.
- **Permissions:** Minimal `permissions: { contents: write }` on the workflow job.
- **Data Branch Persistence Flow (`data` orphan branch) & Alert Ordering:**
  1. Checkout `main` into workspace (code + `config/endpoints.yaml`).
  2. Fetch `data` branch into an isolated directory (e.g., `git worktree` or sparse fetch into `.data_worktree/`).
  3. Run `python -m api_sentinel.runner --db .data_worktree/sentinel.db --config config/endpoints.yaml` (using `PRAGMA journal_mode = DELETE` so no uncommitted WAL sidecar files exist).
  4. Commit and push `sentinel.db` to `origin data` **before** external alert delivery, ensuring durable remote snapshot persistence precedes Discord notifications.
  5. Run `python -m api_sentinel.runner --db .data_worktree/sentinel.db --notify-only` to dispatch pending `notification_outbox` events.
  6. Commit and push updated delivery statuses (`SENT` / `PENDING` / `FAILED`) in `sentinel.db` to `origin data`.
- **Future Alerting Limitations (Retries & Duplicate Delivery):**
  - Alert delivery will use bounded retries (e.g., on HTTP 429/5xx) and remain non-fatal to DB persistence.
  - Because Discord webhooks do not provide idempotency keys and network failures can occur after Discord accepts a request but before the response is read, duplicate or missed alerts remain possible under transient network partitions.
- **Git History Growth Mitigation:**
  - SQLite is a binary file; 48 commits/day = ~1,440 commits/month, causing Git packfile growth over time.
  - **Strategy:** Keep normal commits on `data` for short-term point-in-time recovery, and document/provide a lightweight compaction option (either a monthly orphan-branch squash or retaining the last ~7 days of commits via shallow orphan reset) so repository size stays small while SQLite retains 30–90 days internally.

---

## 12. Free Deployment Strategy and Limitations

### Deployment Topology
- **Monitor Runner:** GitHub Actions on `ubuntu-latest` (public repository gives free unlimited standard runner minutes; even on private repos, ~1 min/run × 1,440 runs/month stays within the 2,000 free minutes).
- **Data Store:** `sentinel.db` committed on the `data` branch of the GitHub repository.
- **Public Dashboard:** Deployed to **Streamlit Community Cloud** pointing at `main` (`dashboard/app.py`).
  - Fetches `https://raw.githubusercontent.com/<owner>/<repo>/data/sentinel.db` over HTTPS into a temporary local file cached via `@st.cache_data(ttl=300)` and opens it with `sqlite3.connect(f"file:{path}?mode=ro", uri=True)`.
  - Includes a manual **"Reload Latest Snapshot"** button that clears Streamlit cache and re-fetches.

### Documented Limitations (Explicitly Surfacing to Users)
1. **GitHub Actions Cron Jitter & Delays:** Scheduled workflows on free GitHub Actions routinely experience 5–20+ minute delays during peak hours and occasional skipped ticks.
2. **Raw GitHub CDN Cache Lag:** `raw.githubusercontent.com` caches objects for up to ~5 minutes, so newly pushed checks may take a few minutes to appear in the dashboard.
3. **Streamlit App Sleep:** Streamlit Community Cloud puts idle apps to sleep; waking takes a few seconds, though monitoring continues uninterrupted in GitHub Actions.
4. **Single-Region Probe:** GitHub-hosted runners probe from Azure US/runner regions; regional network issues can affect results without global multi-region quorum.
5. **Best-Effort Alerting:** Discord webhook rate limits or transient Discord outages can drop an alert; incident state in SQLite remains authoritative.
6. **Sampled Observability Only:** 30-minute sampling cannot detect brief sub-30-minute micro-outages occurring between ticks.

---

## 13. Security Considerations

- **Zero Dynamic Targets (No SSRF):** The public Streamlit dashboard has no URL input fields, no webhook triggers, and no ability to initiate HTTP requests to user-supplied targets.
- **Allowlisted Endpoints Only:** Only URLs committed in `config/endpoints.yaml` are checked. Config validation rejects non-HTTP(S) schemes and obvious local/private hostnames (`localhost`, `127.0.0.1`, `169.254.*`, `10.*`, `192.168.*`).
- **Secret Isolation:** `DISCORD_WEBHOOK_URL` is stored strictly in GitHub Actions Secrets and never passed to Streamlit, committed to Git, or written to SQLite.
- **Data Sanitization:** HTTP response bodies, response headers, and request query parameters are never persisted to SQLite or sent to Discord. Errors are reduced to safe summaries (e.g., `ReadTimeout: timed out after 50s`, `HTTPStatusError: 503`).
- **Read-Only Dashboard DB Access:** SQLite is opened in URI read-only mode (`mode=ro`) on a downloaded copy.

---

## 14. Testing Strategy

All tests run cleanly offline and fast via `pytest` (no live network calls or live Discord webhooks in CI):

| Test Module | Coverage Focus |
| :--- | :--- |
| `test_config.py` | Valid YAML parsing, default values, rejection of invalid schemes/private hosts/bad thresholds/duplicate IDs. |
| `test_checker.py` | Mocked `requests.request` verifying status code matching (`expected_statuses`), latency measurement, timeout handling, and error message sanitization (no body/token leakage). |
| `test_state_machine.py` | Full transition matrix: `UNKNOWN -> UP/DEGRADED/DOWN`, `DEGRADED -> UP` reset, `DEGRADED -> DOWN` at threshold, ongoing `DOWN` suppression, `DOWN -> UP` incident closure & duration calculation. |
| `test_notifier.py` | Discord embed formatting, graceful no-op when webhook URL is unset, non-fatal exception handling when Discord returns 500/timeout. |
| `test_metrics.py` | Observed uptime calculation across 24h/7d/30d windows, empty window handling (`None`), p95 latency math, gap detection (`>75m`), and stale monitor detection. |
| `test_runner_integration.py` | End-to-end run against a temporary SQLite DB with mocked HTTP responses across multiple simulated cycles: verifies DB persistence even when Discord fails, verifies retention pruning (`>=30d`), and verifies single `OPEN` incident invariant. |

---

## 15. Phased Implementation Checklist

- [x] **Phase 1: Project Scaffolding & Configuration**
  - Initialize `pyproject.toml`, `requirements.txt`, `.gitignore`, and package skeleton under `src/api_sentinel/`.
  - Implement `config.py` and create `config/endpoints.yaml` with VelleLog Render placeholder + reference public endpoints.
  - Add `test_config.py`.
- [x] **Phase 2: SQLite Storage & HTTP Checker**
  - Implement `db.py` (schema creation, endpoint sync, run tracking, check persistence, retention pruning).
  - Implement `checker.py` (HTTP checks, timing, sanitized errors).
  - Add `test_checker.py`.
- [x] **Phase 3: State Machine, Incident Tracking & Discord Notifier**
  - Implement `state_machine.py` (consecutive failures, incident lifecycle, deduplication flags).
  - Implement `notifier.py` (Discord webhook embeds, non-fatal delivery).
  - Implement `runner.py` (CLI entry point tying config, DB, checks, state, alerts, and pruning together).
  - Add `test_state_machine.py`, `test_notifier.py`, and `test_runner_integration.py`.
- [x] **Phase 4: Analytics & Production-Grade Streamlit Dashboard**
  - Implement `metrics.py` (24h/7d/30d observed uptime, latency stats, daily heatmap buckets, staleness & gap detection).
  - Add `test_metrics.py`.
  - Configure `.streamlit/config.toml` and build `dashboard/styles.css` + `dashboard/components.py` following the Section 17 UI/UX Design Specification.
  - Implement `dashboard/app.py` (snapshot loader from `data` branch, Overview, Service Details, Incident History, time-range filters, and polished loading/empty/error/stale states).
- [x] **Phase 5: GitHub Actions Workflows & Documentation**
  - Create `.github/workflows/ci.yml` (pytest on push/PR) and `.github/workflows/monitor.yml` (30m schedule, concurrency group, `data` branch persistence).
  - Write `README.md` covering architecture, local setup, `data` branch setup, VelleLog endpoint verification step, and documented limitations.
- [x] **Phase 6: Verification & Deployment**
  - Run full `pytest` suite locally; test monitor runner locally against a temporary SQLite DB and inspect UI locally with Streamlit.
  - Push to GitHub, initialize `data` branch, set `DISCORD_WEBHOOK_URL` secret, test `workflow_dispatch`, deploy dashboard on Streamlit Community Cloud, and enable the verified VelleLog health URL.

---

## 16. Measurable MVP Acceptance Criteria

1. **Automated Execution:** GitHub Actions `monitor.yml` executes on `workflow_dispatch` and 30-minute `schedule` without concurrent corruption, creating/updating `sentinel.db` on the `data` branch while leaving `main` untouched.
2. **Cold-Start & Threshold Accuracy:** Setting `failure_threshold: 2` suppresses alerts on a single simulated failure (`DEGRADED`) and opens exactly one `OPEN` incident + sends one Discord alert on the second consecutive failure (`DOWN`).
3. **Recovery & Non-Duplication:** A subsequent passing check closes the `OPEN` incident with accurate `duration_seconds`, transitions state to `UP`, and sends exactly one Discord recovery alert; repeated failures while `DOWN` send zero extra alerts.
4. **Alert Resilience:** Forcing a Discord HTTP 500 error during a run still persists `check_results`, `endpoint_state`, and `incidents` to `sentinel.db`.
5. **Retention Guarantee:** Database retains $\ge 30$ days of history (default 90 days) and prunes records older than the configured retention period.
6. **Dashboard Independence, Accuracy & Visual Craft:** Streamlit Community Cloud app renders live data from `data/sentinel.db` even when no check is running; uses the dark design system (`.streamlit/config.toml` + `styles.css`) with minimal default Streamlit chrome; supports Overview, Service Details, and Incident History views with `24h`/`7d`/`30d` filters; displays a stale banner when `last_successful_run > 75m`; renders gaps (`>75m`) as missing data rather than downtime; and handles loading/empty/error states without fabricated numbers.
7. **Security Hygiene:** Zero secrets or response bodies exist in Git history, SQLite tables, or Streamlit UI; dashboard provides no arbitrary URL input or active check trigger.
8. **Test Coverage:** 100% of unit and integration tests in `tests/` pass in CI via `pytest` with zero live network dependencies.


---

## 17. UI/UX Design Specification

### 17.1 Visual Direction & Brand Identity
- **Aesthetic Inspiration:** Linear, Vercel, and Better Stack—crisp dark surfaces, `1px` hairline borders, high-contrast tabular data, and zero decorative gradients or visual noise.
- **Brand Identity:** **API Sentinel** uses a minimal inline SVG shield-and-pulse mark paired with a clean geometric wordmark and a muted `PUBLIC STATUS · READ-ONLY` pill in the top header.
- **Data Honesty Principle:** Never render placeholder metrics, interpolated uptime, or synthetic latency values. Missing intervals or uninitialized states are always labeled explicitly.

### 17.2 Color Palette & Accessibility (WCAG AA+)
| Token | Hex / Value | Usage | Contrast / Notes |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#09090B` | Primary page background | Zinc-950 deep neutral |
| `--bg-surface` | `#111114` | Cards, panels, chart containers | Distinct elevation over canvas |
| `--bg-elevated` | `#18181B` | Hover states, table headers, pills | Subtle interactive feedback |
| `--border-subtle` | `#27272A` | `1px solid` card & divider hairlines | Replaces heavy drop shadows |
| `--text-primary` | `#FAFAFA` | Headings, KPI values, active nav | `>15:1` contrast on `#09090B` |
| `--text-secondary` | `#A1A1AA` | Labels, descriptions, table meta | `>6.5:1` contrast on `#111114` |
| `--text-muted` | `#71717A` | Captions, secondary timestamps | Used only for non-critical meta |
| `--accent-primary` | `#60A5FA` | Primary latency series, active focus | Restrained cool blue |
| `--status-up` | `#10B981` | `UP` badge, healthy strip segments | Paired with `rgba(16,185,129,0.12)` bg |
| `--status-degraded` | `#F59E0B` | `DEGRADED` / stale data warning | Paired with `rgba(245,158,11,0.12)` bg |
| `--status-down` | `#EF4444` | `DOWN` badge, open incident alert | Paired with `rgba(239,68,68,0.12)` bg |
| `--status-unknown` | `#52525B` | `UNKNOWN` / `NO DATA` gap segments | Visually distinct from `DOWN` |

### 17.3 Typography & Spacing System
- **Typefaces:** `Inter` for UI labels, navigation, and prose; `JetBrains Mono` for KPI figures, percentages, latency (`ms`), HTTP status codes, and UTC timestamps (with system sans/monospace fallbacks).
- **Tabular Alignment:** `font-variant-numeric: tabular-nums;` enforced across all KPI cards, uptime columns, and latency readouts so numbers align cleanly.
- **Scale & Rhythm:** `1280px` max-width centered container; `4px`/`8px` spacing grid (`16px`–`20px` card padding, `12px`–`16px` grid gaps, `24px` section separation, `8px` card border-radius).

### 17.4 Streamlit Theme & CSS Architecture
- **`.streamlit/config.toml`:** Sets `base="dark"`, `backgroundColor="#09090B"`, `secondaryBackgroundColor="#111114"`, `textColor="#FAFAFA"`, `primaryColor="#60A5FA"`, and `font="sans serif"`.
- **`dashboard/styles.css`:** Loaded once at startup to:
  - Suppress default Streamlit chrome (`#MainMenu`, `footer`, header decoration bar, deploy button) and tighten default vertical padding.
  - Define reusable classes (`.sentinel-header`, `.kpi-grid`, `.kpi-card`, `.status-pill`, `.service-row`, `.heatmap-strip`, `.state-banner`, `.incident-card`) so custom components remain decoupled from internal Streamlit DOM class names.
- **`dashboard/components.py`:** Pure Python helpers returning clean HTML fragments and themed Plotly figures (`paper_bgcolor="rgba(0,0,0,0)"`, `plot_bgcolor="rgba(0,0,0,0)"`, `#27272A` gridlines).

### 17.5 Component Hierarchy & Page Layouts
1. **Persistent Top Header & Control Bar:**
   - **Left:** Inline SVG brand mark + **API Sentinel** title + `Read-Only` badge.
   - **Right:** Global **Time-Range Selector** (`24h` | `7d` | `30d`), **Last Successful Run** indicator (relative age + exact UTC timestamp), and **Refresh Snapshot** button.
   - **Conditional System Banner:** Full-width amber **Stale Data Banner** when `last_successful_run > 75m`, or red **Snapshot Unavailable Banner** on fetch failure.
2. **Primary Navigation (Top Horizontal Tabs):**
   - **Overview** (Landing View):
     - **KPI Summary Row (4 cards):** *Services Operational* (`X / Y`), *Observed Uptime* (selected window + sample coverage %), *Median / p95 Latency*, and *Active Incidents*.
     - **Service Health Table & Uptime Strip:** Compact list of configured endpoints showing status pill, name, sanitized host, 24h/7d/30d observed uptime, latest latency, last checked UTC, and a 48-slot / 30-day **Uptime Status Strip** (green = UP, amber = DEGRADED, red = DOWN, zinc = No Data).
     - **Latency Comparison Chart:** Multi-series interactive Plotly line chart across enabled endpoints with `connectgaps=False`.
   - **Service Details** (Single-Endpoint Deep Dive):
     - Endpoint selector + config metadata bar (`Method`, `Expected Status`, `Timeout`, `Failure Threshold`).
     - Endpoint-specific 4-card KPI row (*Observed Uptime*, *Sample Coverage*, *Avg / p95 Latency*, *Consecutive Failures*).
     - **Interactive Latency & Status Chart:** Plotly time-series with hover tooltips (UTC time, HTTP status, `ms`, error summary) and explicit breaks for gaps `>75m`.
     - **30-Day Uptime Heatmap:** Daily tile grid colored by observed uptime tier (`100%`, `95–99.9%`, `<95%`, `No Data`) with hover details.
     - **Recent Check Log:** Filterable/scrollable table of recent checks with status badges and sanitized error summaries.
   - **Incident History** (Audit Log):
     - Filters by Endpoint and Status (`All`, `OPEN`, `RESOLVED`).
     - **Incident Timeline Cards / Table:** Displays Incident ID, Endpoint, Status pill, `Started At (UTC)`, `Confirmed At (UTC)`, `Resolved At (UTC)`, `Duration`, `Failed Checks`, `Last Error`, and Discord notification delivery badges.

### 17.6 Loading, Empty, Error & Stale States
- **Loading:** Clean minimal spinner/skeleton placeholder during initial `sentinel.db` download.
- **Empty:** Bordered neutral state card (e.g., *"No incidents recorded in the selected window"* or *"No check results recorded yet"*); never backfilled with zeros or dummy rows.
- **Error:** Graceful fallback to last cached local snapshot if `raw.githubusercontent.com` fails (with stale warning), or a clear non-crashing error card with a retry button if no cache exists.
- **Stale Data:** Persistent amber warning banner + muted `STALE` indicator when `now_utc - last_successful_run > 75m`, keeping last known check values clearly timestamped rather than flipping services to `DOWN`.

### 17.7 Responsive Behavior
- Custom HTML KPI grids use `display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px;` so cards reflow smoothly from 4 columns (desktop) → 2 columns (tablet) → 1 column (mobile).
- Dense tables and uptime heatmaps sit inside `overflow-x: auto` wrappers to prevent horizontal page overflow on narrow viewports.
- Plotly charts use `use_container_width=True` with compact margins (`l=12, r=12, t=28, b=12`) and horizontal legend placement on top.

### 17.8 Documented Streamlit Limitations & Practical Mitigations
| Limitation | Impact | Practical Mitigation (No Stack Change) |
| :--- | :--- | :--- |
| **Full-script reruns on interaction** | Clicking tabs or filters re-executes `app.py`, risking sluggish UI if DB queries repeat. | Cache `sentinel.db` download (`@st.cache_data(ttl=300)`) and cache parsed DataFrames/aggregations keyed by `(db_mtime, window, endpoint_id)`. |
| **Brittle internal DOM class names** | Overriding Streamlit's auto-generated `st-*` CSS classes can break on Streamlit upgrades. | Use `.streamlit/config.toml` for native theme tokens and render custom KPI cards, status pills, and heatmaps via semantic HTML classes in `dashboard/styles.css`. |
| **Limited native layout responsiveness** | `st.columns(4)` can look cramped on mid-sized viewports. | Use `st.columns` only for top-level structural splits and use CSS Grid (`auto-fit, minmax(...)`) inside custom HTML blocks for KPI cards and strips. |
| **Raw GitHub CDN cache lag (~5m)** | New GitHub Actions commits may not appear immediately on click of Refresh. | Display both `Last Monitor Run (UTC)` and `Snapshot Fetched At (UTC)` clearly, and document the ~5m CDN TTL in the UI footer/README. |

---

## 18. Local Implementation Status (2026-12-12)

This section records verified local progress. It does not alter the acceptance criteria in Sections 15 and 16.

### Completed locally
- **Phases 1-4 (local implementation):** configuration/validation, SQLite persistence, HTTP checker, state machine and incident lifecycle, Discord outbox/notifier, runner, analytics, and the three-view Streamlit dashboard.
- **UI polish and visual pass:** custom HTML rendering hardened, widget theming added, responsive layout verified at 1440 px and 390 px with zero console errors. Screenshots are in `docs/screenshots/`.
- **Phase 06 audit (this phase):**
  - Checker streams responses instead of downloading bodies.
  - SSRF validation rejects alternate numeric host encodings.
  - Remote snapshot download is HTTPS-only, streamed, and capped at 64 MiB.
  - Interrupted `RUNNING` runs are reconciled to `FAILED`.
  - Remote snapshot temp files are always cleaned up.
  - Demo database generation reduced from ~19.3 s to ~0.97 s.
  - Dev tooling upgraded (pytest 9.x, current pip) and `pip-audit` is clean.
  - **82 tests pass; total coverage 91%.**
  - Audit details, residual risks, and deployment recommendations are in `docs/SECURITY_AUDIT.md`.

### Intentionally deferred (out of Phase 06 scope)
- GitHub Actions workflows (`ci.yml`, `monitor.yml`), the `data` branch, and remote repository setup.
- `README.md` and publication documentation.
- Streamlit Community Cloud deployment and any remote deployment.
- Live Discord webhook delivery testing.
- Enabling the VelleLog endpoint (placeholder URL remains disabled).

### Known limitations
See `docs/SECURITY_AUDIT.md` Section 6 (DNS rebinding, snapshot redirects, query-string secrets, disabled-endpoint incidents, nominal 30-minute analytics cadence, duplicate telemetry, time-to-headers latency, public read-only dashboard, non-durable demo generation).

---

## 19. Phase 07 Deployment Architecture and Status (2026-12-12)

### Target architecture
- **Monitoring:** GitHub Actions `monitor.yml`, cron `7,37 * * * *` plus `workflow_dispatch`, Ubuntu, Python 3.12, `contents: write`, serialized by a concurrency group.
- **Persistence:** orphan `data` branch containing only `sentinel.db`. The workflow restores, validates, checks, snapshots, publishes, then dispatches Discord notifications, then publishes delivery statuses. No force-pushes in automation.
- **Dashboard:** Streamlit Community Cloud, `dashboard/app.py`, remote mode reading `https://raw.githubusercontent.com/RoXaish/API-Sentinel/data/sentinel.db`. Read-only; no Discord credentials.
- **CI:** `ci.yml` runs pytest with coverage on pushes/PRs to `main` and manual dispatch, plus an informational `pip-audit`.
- **Notifications:** existing outbox, `DISCORD_WEBHOOK_URL` stored only as a GitHub Actions secret.

### Completed locally
- VelleLog backend hostname verified from `RoXaish/VelleLog` (`frontend/vercel.json`): `https://vellelog-1.onrender.com/health` returns `200 {"status":"ok"}`. Endpoint enabled with a 50 s timeout and threshold 2.
- Dashboard supports `st.secrets` bridging for remote mode and bootstraps `src`-layout imports without an editable install.
- Runtime dependencies pinned; CI/monitor workflows and the data-branch publisher added; publisher tested against a temporary bare remote (orphan creation and fast-forward update).
- Initial database seeded with one real cycle (VelleLog, GitHub API, JSONPlaceholder all UP); inspected for secrets and validated.
- `docs/DEPLOYMENT.md` written with exact setup, operations, and recovery procedures.

### Completed deployment (2026-12-12) and production verification (2026-12-13)
- GitHub CLI authenticated as `RoXaish` (scopes include `repo`, `workflow`). Public repository `RoXaish/API-Sentinel` created; `main` and `data` pushed without history rewrite.
- CI run 48953838072 succeeded with all 82 tests; coverage artifact uploaded. Follow-up pushes 48954294182 and 48956111089 also passed.
- Monitoring runs succeeded: dispatches 48953952991, 48954108608, scheduled run 49049241898, and dispatch 49078219893. The data branch advanced `33e7994` -> `13aaf92` -> `0043a14` -> `432465e` -> `448788b` by fast-forward only.
- Published database validated at 2026-12-13T06:46:18Z: 5 runs, 15 checks, 3 endpoint states, 0 incidents, `integrity_check` ok, 80 KiB.
- VelleLog monitored successfully every cycle (HTTP 200; warm ~35-215 ms, Render cold starts up to ~42 s tolerated by the 50 s timeout and threshold 2).
- Public snapshot accessible at `https://raw.githubusercontent.com/RoXaish/API-Sentinel/data/sentinel.db` (HTTP 200, valid SQLite).
- Discord: `DISCORD_WEBHOOK_URL` stored as a GitHub Actions secret (2026-12-12T08:58:35Z). Outbox is empty (0 incidents), so live delivery has not been exercised.
- Streamlit Community Cloud: app deployed in remote mode at `https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/`.
- Public dashboard verified anonymously 2026-12-13: HTTP 200, `REMOTE · READ-ONLY`, no authentication prompt, genuine snapshot data.
- All three views verified (Overview, Service Details, Incident History) plus controls: service selector, incident status filter, 24h/7d/30d ranges, Refresh Data, and View Service Details jump.
- Mobile responsive at 390x844: navigation visible, service details reachable, zero horizontal overflow.
- Production screenshots captured in `docs/screenshots/production/` (8 files, desktop and mobile).

### Phase 07 verification matrix

| Area | Verified result |
| :-- | :-- |
| Anonymous dashboard access | PASS — HTTP 200, no auth |
| Remote read-only mode | PASS — `REMOTE · READ-ONLY` badge |
| Genuine monitoring data | PASS — 3 services, 15/15 checks, 5 runs |
| Scheduled trigger | PASS — run 49049241898 (schedule) |
| History accumulation | PASS — 5 runs, monotonic data-branch commits |
| Overview view | PASS |
| Service Details view | PASS |
| Incident History view | PASS — explicit empty state, 0 incidents |
| Interactive controls | PASS — selector, filter, ranges, refresh, jump |
| Mobile responsiveness | PASS — 390x844, 0 px overflow |

### Known limitations (unchanged)
- GitHub may delay or drop scheduled runs for new/low-traffic repositories; trigger `monitor.yml` manually if expected runs are missing.
- Streamlit Community Cloud sleeps after 12 hours of inactivity; the first visit wakes it (~30 s).
- Render free-tier cold starts produce high latency samples (up to ~42 s), tolerated by configuration.
- Discord alert delivery remains unexercised until an incident or an authorized test occurs.

**Deployment status: DEPLOYED. Phase 07 complete.** Next: Phase 08 — final README and LinkedIn publication (await approval).

See `docs/DEPLOYMENT.md` for the full operational guide.

---

## 20. Phase 08 — Final Publication and Completion (2026-12-13)

### Deliverables
- Final `README.md` with branding, live link, CI badge, architecture diagram, production screenshots, setup, testing, security, and limitations.
- MIT `LICENSE`.
- `docs/LINKEDIN_ASSETS.md` — recommended production screenshot order.
- `docs/LINKEDIN_POST.md` — ready-to-publish announcement (~220 words).
- `docs/PORTFOLIO.md` — portfolio description, resume bullets, skills, and interview explanation.
- Repository description, homepage, and topics configured; `v1.0.0` release published.
- Final verification: full test suite, dashboard accessibility, snapshot integrity, workflow health, link and screenshot paths, visibility, and secret scan.

### Phase status (all complete)

| Phase | Scope | Status |
| :-- | :-- | :-- |
| 01 | Project scaffolding and configuration | Complete |
| 02 | SQLite storage and HTTP checker | Complete |
| 03 | State machine, incidents, Discord notifier | Complete |
| 04 | Analytics and Streamlit dashboard | Complete |
| 05 | GitHub Actions workflows and documentation | Complete |
| 06 | Verification and deployment | Complete |
| 07 | Production deployment and verification | Complete |
| 08 | Final README, portfolio, LinkedIn publication | Complete |

**Project status: COMPLETE — publicly deployed, documented, and portfolio-ready.** Project 52 — Week 01/52 ends here.
