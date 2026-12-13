# API Sentinel — Deployment Guide

This document describes the free-tier production architecture, exact setup steps, and operational procedures. It reflects the verified state of the deployment on 2026-12-13.

> **Current status: DEPLOYED — Phase 07 complete.** The public repository, CI, scheduled monitoring pipeline, Discord secret, and the public Streamlit dashboard are live and verified. See [Verified deployment results](#verified-deployment-results) and [Phase 07 completion](#14-phase-07-completion).

## Verified deployment results (2026-12-13)

| Component | Verified result |
| :-- | :-- |
| Public repository | <https://github.com/RoXaish/API-Sentinel> — public, default branch `main` |
| Public snapshot | <https://raw.githubusercontent.com/RoXaish/API-Sentinel/data/sentinel.db> — HTTP 200, 80 KiB, `integrity_check` ok |
| CI workflow | [Run 48953838072](https://github.com/RoXaish/API-Sentinel/actions/runs/48953838072) — success, 82 tests, coverage artifact uploaded; follow-up pushes [48954294182](https://github.com/RoXaish/API-Sentinel/actions/runs/48954294182) and [48956111089](https://github.com/RoXaish/API-Sentinel/actions/runs/48956111089) also succeeded |
| Monitoring runs | Dispatch [48953952991](https://github.com/RoXaish/API-Sentinel/actions/runs/48953952991), dispatch [48954108608](https://github.com/RoXaish/API-Sentinel/actions/runs/48954108608), **scheduled** [49049241898](https://github.com/RoXaish/API-Sentinel/actions/runs/49049241898), dispatch [49078219893](https://github.com/RoXaish/API-Sentinel/actions/runs/49078219893) — all success |
| Data branch history | `33e7994` -> `13aaf92` -> `0043a14` -> `432465e` -> `448788b`; fast-forward updates only, no rewrite |
| Published database | 5 runs, 15 checks, 3 endpoint states, 0 incidents, `integrity_check` ok at 2026-12-13T06:46:18Z |
| Scheduled monitoring | Cron trigger verified by scheduled run 49049241898 at 2026-12-13T01:05:58Z. GitHub throttled repeats during the repository's first day, so a manual dispatch (49078219893) was used to confirm continued accumulation. |
| VelleLog monitoring | HTTP 200 every cycle; warm latency ~35-215 ms, Render free-tier cold starts up to ~42 s, tolerated by the 50 s timeout and failure threshold 2 |
| Discord alerts | `DISCORD_WEBHOOK_URL` secret set 2026-12-12T08:58:35Z. The notification outbox is empty (0 incidents), so no live delivery has been exercised. |
| Streamlit dashboard | <https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/> — public, anonymous HTTP 200, `REMOTE · READ-ONLY`, all three views verified |

Production screenshots for all views and both breakpoints are stored in `docs/screenshots/production/` (8 files, captured 2026-12-13 against live remote data).

## 1. Architecture

```text
GitHub Actions: Monitor workflow (cron 7,37 * * * *, workflow_dispatch)
        |
        | 1. restore sentinel.db from the data branch (validate first)
        | 2. check enabled public endpoints
        | 3. persist checks, state, incidents, outbox events
        | 4. publish a validated standalone snapshot to the data branch
        | 5. dispatch pending Discord notifications (after persistence)
        | 6. publish notification delivery statuses
        v
GitHub data branch (sentinel.db, public)
        |
        | HTTPS raw download (validated, size-capped, read-only)
        v
Streamlit Community Cloud: dashboard/app.py (remote mode, read-only)
        |
        +-- VelleLog backend   https://vellelog-1.onrender.com/health
        +-- GitHub API         https://api.github.com/
        +-- JSONPlaceholder    https://jsonplaceholder.typicode.com/posts/1
```

The dashboard never receives `DISCORD_WEBHOOK_URL`. Only the monitoring workflow holds the notification secret.

## 2. Verified target endpoints

| Endpoint | URL | Notes |
| :-- | :-- | :-- |
| VelleLog Backend API | `https://vellelog-1.onrender.com/health` | Verified `200 {"status":"ok"}`. Render hostname confirmed in `RoXaish/VelleLog` `frontend/vercel.json`. 50 s timeout, threshold 2. |
| GitHub Public API | `https://api.github.com/` | Baseline public service. |
| JSONPlaceholder | `https://jsonplaceholder.typicode.com/posts/1` | Baseline public service. |

The previously documented `https://vellelog-backend.onrender.com/health` returns 404; the deployed service is `vellelog-1.onrender.com`.

## 3. GitHub repository setup

Repository: `https://github.com/RoXaish/API-Sentinel` (public), created during Phase 07. The commands below are retained for reproducibility.

### Option A — GitHub CLI (recommended)

```powershell
winget install --id GitHub.cli -e --accept-source-agreements --accept-package-agreements
gh auth login          # GitHub.com -> HTTPS -> authenticate in browser
gh auth status         # confirm account is RoXaish
cd C:\API-Sentinel
gh repo create RoXaish/API-Sentinel --public --source=. --remote=origin --push
git push -u origin data
```

### Option B — GitHub website

1. Create a new **public** repository named `API-Sentinel` under `RoXaish`. Do not initialize it with a README, license, or `.gitignore`.
2. From `C:\API-Sentinel`:

```powershell
git remote add origin https://github.com/RoXaish/API-Sentinel.git
git branch -M main
git push -u origin main
git push -u origin data
```

`main` contains source, tests, workflows, docs, and screenshots. `data` contains only `sentinel.db`.

## 4. GitHub Actions configuration

### `monitor.yml`
- Cron: `7,37 * * * *` (UTC; twice per hour, offset from the top of the hour to reduce delay).
- Manual trigger: `workflow_dispatch`.
- Runner: `ubuntu-latest`, Python 3.12, 20-minute timeout.
- Permissions: `contents: write` (needed to push the data branch).
- Concurrency: group `api-sentinel-monitor`, `cancel-in-progress: false`.
- Restores the snapshot, runs one cycle, publishes, then dispatches notifications, then publishes delivery statuses.
- Endpoint outages do not fail the workflow; infrastructure or persistence failures do.
- Never force-pushes during normal execution. If the data branch advances unexpectedly, the run fails without overwriting it.
- Verified: dispatch runs 48953952991 and 48954108608 succeeded; the second fast-forwarded `13aaf92..0043a14`.

### `ci.yml`
- Triggers: pushes and pull requests to `main`, plus `workflow_dispatch`.
- Runner: `ubuntu-latest`, Python 3.12, 15-minute timeout, `contents: read`.
- Installs `requirements-dev.txt`, runs the full pytest suite with coverage, uploads `coverage.xml`, and runs an informational `pip-audit`.
- Does not depend on live APIs or Discord.
- Verified: run 48953838072 succeeded with all 82 tests passing.

### Manual monitoring run

```powershell
gh workflow run monitor.yml
gh run list --workflow=monitor.yml
gh run watch
```

Or use **Actions -> Monitor -> Run workflow** in the browser.

## 5. Data branch

The `data` branch is an orphan branch containing only `sentinel.db`. The workflow:
1. Restores `sentinel.db` from `origin/data` and validates it.
2. If the branch does not exist, initializes a new database.
3. Never replaces a valid database after a retrieval/auth failure; it exits instead.
4. Builds a consistent snapshot with the SQLite backup API, validates `integrity_check` and required tables, and commits only `sentinel.db`.
5. Dispatches notifications only after the snapshot push succeeds.
6. Commits delivery-status changes in a second snapshot only when they exist.

Prevented failure modes:
- Retrieval/auth failure -> no empty database is created.
- Remote history advanced -> run fails instead of force-pushing.
- Corrupt snapshot -> validation fails before commit.
- Unhealthy endpoint -> the workflow still succeeds and records data.

### History growth and maintenance

Each run adds a commit containing the full SQLite snapshot. Git compresses similar snapshots, but commit count and repository size still grow over time. Practical guidance:

- Keep retention at 90 days (default). Pruning keeps the database bounded (roughly a few MB at three endpoints and 30-minute cadence).
- Inspect growth: `git count-objects -vH` after fetching `data`.
- Optional monthly compaction (manual, after downloading a backup):

```powershell
git fetch origin data
git worktree add ..\as-data origin/data
cd ..\as-data
git checkout --orphan data-compact
git add sentinel.db
git commit -m "data: compact snapshot history"
git push --force-with-lease origin data-compact:data
```

Force-push is **not** used by automation. Only perform the manual compaction above after verifying the snapshot and storing a backup. Then remove the worktree: `git worktree remove ..\as-data --force`.

- Optional `VACUUM` before a manual publish reduces file size after large deletions:

```powershell
sqlite3 sentinel.db "VACUUM;"
```

Validate the result with `.github/scripts/validate_db.py` before publishing.

### Database inspection before publication

The committed snapshot contains only public endpoint URLs, check results, states, incidents, and outbox payloads. It must never contain webhook URLs, tokens, request headers, or response bodies. Before publishing manually:

```powershell
python .github/scripts/validate_db.py sentinel.db
```

## 6. Discord alerts

### Create the webhook

1. In Discord, open **Server Settings -> Integrations -> Webhooks**.
2. Click **New Webhook**, choose the destination channel, and copy the **Webhook URL**.
3. Treat the URL as a password. Do not paste it into chat, source files, issues, or logs.

### Store it as a GitHub Actions secret

1. Repository **Settings -> Secrets and variables -> Actions -> New repository secret**.
2. Name: `DISCORD_WEBHOOK_URL`.
3. Value: the webhook URL.

With GitHub CLI:

```powershell
gh secret set DISCORD_WEBHOOK_URL       # prompts, keeps the value out of shell history
```

Behavior:
- The existing notification outbox deduplicates per incident/event and applies bounded retries.
- If the secret is absent, monitoring continues and events remain queued.
- Delivery failures are reported as workflow warnings, separate from monitoring failures.
- Delivery is best-effort; a retry after an ambiguous network failure can produce a duplicate message.

Do not add this secret to Streamlit.

## 7. Streamlit Community Cloud deployment

1. Sign in at <https://share.streamlit.io> with the GitHub account that owns the repository.
2. **Create app -> Deploy a public app from GitHub**.
3. Repository: `RoXaish/API-Sentinel`.
4. Branch: `main`.
5. Main file path: `dashboard/app.py`.
6. Python version: select **3.12** if offered (the app requires Python >= 3.12).
7. In **Advanced settings -> Secrets**, paste:

```toml
API_SENTINEL_DASHBOARD_MODE = "remote"
API_SENTINEL_SNAPSHOT_URL = "https://raw.githubusercontent.com/RoXaish/API-Sentinel/data/sentinel.db"
API_SENTINEL_REPO_URL = "https://github.com/RoXaish/API-Sentinel"
```

8. Deploy. The assigned public URL is <https://api-sentinel-b6pcjrajperkemavzta9fe.streamlit.app/>. Verified 2026-12-13: anonymous HTTP 200, `REMOTE · READ-ONLY`, all three views and the mobile layout working against live data.

The app:
- Bootstraps `C:\...`-independent paths at runtime and works from a plain `pip install -r requirements.txt` environment (no editable install required).
- Defaults to the configured remote snapshot in production.
- Keeps local and demo modes available for development.
- Never substitutes synthetic demo data when production data is missing or invalid.
- Opens SQLite read-only and exposes no write or trigger functionality.
- Handles an empty initial history with explicit empty states.

### If Python 3.12 is not offered

Choose the highest available supported version >= 3.12. If only 3.11 is offered, stop: the project requires 3.12. Re-check Streamlit's supported versions before changing `requires-python`.

## 8. Environment variables and secrets

| Name | Where | Purpose |
| :-- | :-- | :-- |
| `DISCORD_WEBHOOK_URL` | GitHub Actions secret only | Notification delivery. Never in the dashboard. |
| `API_SENTINEL_CONFIG` | Local/CI (optional) | Path to endpoints YAML. |
| `API_SENTINEL_DB` | Local/CI (optional) | Local SQLite path. |
| `API_SENTINEL_DASHBOARD_MODE` | Streamlit secret / env | `remote` in production; `local`/`demo` for development. |
| `API_SENTINEL_SNAPSHOT_URL` | Streamlit secret / env | Public data-branch snapshot URL. |
| `API_SENTINEL_REPO_URL` | Streamlit secret / env | Repository link in the header. |
| `API_SENTINEL_DEMO_DB` | Local/CI (optional) | Demo database path. |

No other secrets are required.

## 9. Monitoring schedule and freshness

- Schedule: minute 7 and 37 of every hour (UTC).
- Verified 2026-12-13: the scheduled trigger fired successfully (run 49049241898). GitHub may delay or drop scheduled runs on new or low-traffic repositories; trigger `monitor.yml` manually if expected runs are missing. The workflow remains active.
- Stale threshold: 75 minutes. A delayed or dropped schedule can show the stale banner; this is not endpoint downtime.
- Gaps in charts/heatmaps indicate missing monitoring intervals, not outages.
- GitHub disables scheduled workflows in public repositories after 60 days without repository activity. If notifications stop, check **Actions** and re-enable; a commit or manual dispatch restores activity.

## 10. Free-tier limitations

- **GitHub Actions:** free for standard runners in public repositories. Scheduled runs can be delayed during high load and may be dropped; the minimum interval is 5 minutes. Scheduled workflows run only on the default branch.
- **Streamlit Community Cloud:** apps sleep after 12 hours without traffic and wake when visited. Approximate limits: 0.078-2 CPU cores, 690 MB-2.7 GB memory, 50 GB storage; Debian Linux, US-hosted, updates rate-limited to 5/minute. Limits may change.
- **Render Free:** spins down after 15 minutes idle; cold start about one minute; 512 MB RAM; 750 instance-hours/month; ephemeral filesystem.
- **GitHub raw content:** CDN caching can delay newly published snapshots by several minutes. The dashboard shows both snapshot fetch time and last run time.
- **Discord:** rate limits and occasional transient failures; delivery is best-effort.

Do not describe the system as 24/7, real-time, or guaranteed.

## 11. Troubleshooting

| Symptom | Likely cause | Action |
| :-- | :-- | :-- |
| Monitor fails at restore | Network/auth outage or corrupt snapshot | Inspect the step log; do not force-push; retry the workflow. |
| "data branch advanced" error | Concurrent/manual data change | Re-run the workflow; it will restore the newer snapshot. |
| Snapshot validation fails | Corrupt or incompatible database | Restore a prior `data` commit and validate before republishing. |
| Monitoring shows VelleLog down | Render cold start or real outage | Threshold 2 tolerates one cold-start miss; verify `/health` manually. |
| Dashboard stale banner for hours | Dropped schedule or disabled workflow | Check Actions; run `monitor.yml` manually; re-enable scheduled workflows. |
| Dashboard shows empty state | Snapshot not published yet | Run the monitor workflow once and wait for raw CDN refresh. |
| Discord 401/404 | Webhook deleted or rotated | Replace the `DISCORD_WEBHOOK_URL` secret. |
| Streamlit "Oh no" | Resource limits | Reboot the app; check Cloud logs. |
| App asleep | 12-hour inactivity | Visit the URL and click to wake it. |

## 12. Recovery procedures

### Restore a previous snapshot

```powershell
git fetch origin data
git log --oneline origin/data
git show <commit>:sentinel.db > recovered.db
python .github/scripts/validate_db.py recovered.db
```

Publish the recovered file through a controlled manual commit to `data` only after validation.

### Recover from a failed monitoring run

1. Open the failed run log and identify the step.
2. If the failure was before the publish step, the remote data branch is unchanged.
3. Re-run the workflow. A new `github.run_attempt` produces a new run key.
4. If the failure was Discord-only, pending events remain queued for the next cycle.

### Recover a disabled schedule

Actions -> Monitor -> **Enable workflow**, then run it manually once. Keep occasional repository activity within 60-day windows.

## 13. Operational checklist

- [x] GitHub repository exists and is public.
- [x] `main` and `data` branches are pushed.
- [x] CI passes on `main`.
- [x] `monitor.yml` runs manually and publishes a valid snapshot.
- [x] Multiple consecutive runs accumulate history without shrinking it (5 runs, 15 checks).
- [x] `DISCORD_WEBHOOK_URL` secret is set (if alerts are desired).
- [ ] A controlled notification test is performed only with explicit authorization.
- [x] Streamlit app is deployed with remote-mode secrets.
- [x] Public URL loads, all three views work, mobile layout is intact.
- [x] Dashboard shows real monitoring data and accurate freshness.
- [x] No secrets, tracebacks, or synthetic data are exposed.

## 14. Phase 07 completion

Completed during Phase 07:
- GitHub authentication as `RoXaish`; public repository creation; `main`/`data` pushes; CI verification.
- Monitoring cycles: two dispatches and one scheduled run, plus a later dispatch to confirm continued accumulation.
- Live VelleLog verification (HTTP 200; cold-start tolerant).
- `DISCORD_WEBHOOK_URL` secret stored as a GitHub Actions secret.
- Streamlit Community Cloud app deployed in remote mode with read-only access.
- Public dashboard verified anonymously: HTTP 200, `REMOTE · READ-ONLY`, all three views, interactive controls, and the mobile layout.
- Production screenshots captured for desktop and mobile breakpoints.

Optional follow-up (requires explicit authorization): perform a controlled Discord alert test after an incident or via a synthetic outbox event. No incidents have occurred to date, so alert delivery has not been exercised.

**Deployment status: DEPLOYED. Phase 07 complete.**
