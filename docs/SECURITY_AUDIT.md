# API Sentinel — Security & Production Readiness Audit

- **Date:** 2026-12-12
- **Scope:** Local implementation (`src/api_sentinel`, `dashboard`, `tests`, configuration and packaging). GitHub Actions, remote repositories, deployment, and live Discord delivery were explicitly out of scope for this phase.
- **Method:** Manual code review of every module, adversarial reasoning about trust boundaries, targeted regression tests, full test suite, coverage, performance benchmarks, secret pattern scan, and dependency vulnerability scan (`pip-audit`).
- **Environment:** Windows 10/11, Python 3.12.4, SQLite, pytest 9.2.0.

## 1. Executive Summary

The local implementation is in a sound state for the next phase (CI and deployment preparation). Five genuine defects were found and fixed, including two resource-exhaustion issues and an SSRF allowlist bypass. The remaining items are documented, accepted limitations with low likelihood and/or bounded impact.

**Verdict:** READY to proceed to CI/deployment work, subject to the residual risks in Section 6. No deployment, remote repository, GitHub Actions, or live notification configuration was performed.

## 2. Findings and Remediation

| # | Severity | Finding | Status | Fix |
| :-- | :-- | :-- | :-- | :-- |
| 1 | High | Remote dashboard snapshot download read an unbounded response into memory (memory exhaustion / DoS). | Fixed | HTTPS-only, streamed reads, `Content-Length` pre-check, 64 MiB hard cap (`MAX_SNAPSHOT_BYTES`), 256 KiB chunks, response closed in `finally`. |
| 2 | High | Health checker downloaded full response bodies even though only headers/status are needed. | Fixed | `stream=True` and immediate `response.close()`. `response_time_ms` now measures time-to-response-headers (documented). |
| 3 | Medium | SSRF allowlist bypass via alternate numeric host encodings (`2130706433`, `0x7f000001`, `0177.0.0.1`, `127.1`) that resolve to loopback but escaped `ipaddress`. | Fixed | Numeric hosts are canonicalized with `socket.inet_aton` (no DNS) → `inet_ntoa` → re-checked against private/loopback/link-local/multicast/reserved/unspecified rules. |
| 4 | Medium | Interrupted or crashed monitoring runs stayed `RUNNING` forever, corrupting run history. | Fixed | `reconcile_stale_runs()` marks `RUNNING` rows older than 6 hours as `FAILED` at the start of the next cycle, preserving notes. |
| 5 | Low | Remote snapshot temp file could leak if the write failed before its path was recorded. | Fixed | Temp path is captured before writing; `finally` always unlinks when present. |
| 6 | Low (performance) | Demo database generation took ~19.3 s because each simulated tick performed multiple fsync-backed commits. | Fixed | Disposable demo DB uses `journal_mode=MEMORY` and `synchronous=OFF`; generation is now ~0.97 s. Determinism and output content are unchanged. |
| 7 | Info (dev) | `pytest` 8.4.2 had advisory PYSEC-2026-1845 (local UNIX temp-dir issue). | Fixed | Dev tooling upgraded to pytest 9.2.0; dev constraints now `pytest>=9.0.3,<10.0`. |
| 8 | Info (tooling) | `pip` 24.0 reported several installer advisories. | Fixed (env) | Venv pip upgraded to 26.3.1; `pip-audit` is now clean. pip is a build tool, not a runtime dependency. |
| 9 | Low | Duplicate / out-of-order check telemetry can be persisted. | Accepted | Raw telemetry is retained; the state machine has a per-endpoint timestamp guard, and duplicates are ignored for transitions. Analytics may count them (see Section 6). |
| 10 | Low | Endpoint URLs containing query strings would be persisted in a published snapshot. | Accepted | `sanitize_display_url()` strips query/fragment/credentials in the UI. Operators must not put secrets in URLs. |
| 11 | Low | DNS rebinding could resolve an approved hostname to a private IP at request time. | Accepted | Endpoint set is operator-controlled; validation is static. Residual risk documented. |

## 3. Verified Security Controls

### 3.1 Monitoring and SSRF
- Only endpoint URLs from `config/endpoints.yaml` are checked; the dashboard has no URL input or active-check trigger.
- Scheme allowlist (`http`, `https`), method allowlist (`GET`, `HEAD`), blocked hostnames (`localhost`, `localhost.localdomain`, `ip6-localhost`) and suffixes (`.localhost`, `.local`, `.internal`).
- Canonical and alternate numeric IP forms rejected when private, loopback, link-local, multicast, reserved, or unspecified (IPv4 and IPv6).
- Checker disables redirects (`allow_redirects=False`), enforces TLS verification (`verify=True`), and downloads no body content.

### 3.2 Dashboard Data Handling
- SQLite opened read-only with URI `?mode=ro`; a regression test asserts writes are rejected.
- Snapshot validation: minimum size, SQLite magic header, `PRAGMA integrity_check`, required tables.
- Remote snapshots: HTTPS-only, bounded download, SQLite header check, temp file always cleaned up.
- All custom HTML is emitted through `render_html()`; interpolated values pass through `esc()`. No user-supplied HTML is rendered.
- Displayed URLs are sanitized; credentials and query strings are never shown.
- On remote fetch failure the UI never substitutes demo data; it shows an explicit empty/error state.

### 3.3 Persistence Integrity
- Foreign keys enforced (`PRAGMA foreign_keys = ON`) and covered by tests.
- `CHECK` constraints on statuses, booleans, latencies, thresholds, and run states.
- Partial unique index enforces **one `OPEN` incident per endpoint** (tested).
- Unique `(incident_id, event_type)` prevents duplicate outbox events.
- Atomic transactions for check ingestion and state transitions; duplicate `run_key` rejected.

### 3.4 Notifications
- Webhook URL is environment-only (`DISCORD_WEBHOOK_URL`), never persisted to SQLite or shipped to the dashboard.
- Only `https://` webhook URLs are used.
- Discord payloads are built when the event is enqueued and stored as `payload_json`; later incident mutations cannot alter a queued notification (regression test: delayed recovery after mutation).
- Discord response bodies are never stored; errors are reduced to status codes/short summaries.
- Temporary 4xx/5xx/429 failures retry with bounded attempts and backoff; permanent 4xx mark the event `FAILED`. No live webhook was called during this audit.

### 3.5 Secret Hygiene
- `.env` is absent and ignored; `.env.example` contains only empty placeholders.
- No real database files are tracked/committed (`*.db`, `data/` ignored).
- Secret-pattern scan (Discord webhooks, private keys, AWS/GitHub/OpenAI/Slack tokens, hardcoded passwords) found only synthetic `.../webhooks/123/abc` placeholders in tests.
- No secrets are written to SQLite, logs, or the UI.

## 4. Dependency Audit

`pip-audit` (against the installed environment): **No known vulnerabilities found.** The local project itself is skipped because `api-sentinel` is not published to PyPI.

Runtime versions audited: `requests 2.34.2`, `streamlit 1.68.0`, `pandas 2.3.3`, `plotly 5.24.1`, `numpy 2.5.5`, `PyYAML 6.0.4`.

Recommendation: when GitHub Actions is added in a later phase, run `python -m pip install --upgrade pip` and `pip-audit -r requirements.txt` in CI. Do not add `pip-audit` to runtime dependencies.

## 5. Test, Coverage, and Performance Evidence

### 5.1 Tests
- **82 tests passed** (`pytest -q`), no live network or Discord calls.
- Added/updated regression coverage:
  - Checker uses `stream=True`.
  - SSRF rejection for IPv4-mapped IPv6 and decimal/hex/octal numeric hosts.
  - Remote snapshot rejects non-HTTPS, declared oversize, and chunked oversize; no demo fallback on failure.
  - Read-only dashboard DB rejects writes; credential/query sanitization.
  - DB foreign-key enforcement, single-open-incident invariant, stale-run reconciliation, snapshot `foreign_key_check`.
  - Notifier frozen payload on delayed recovery; permanent 4xx failure; 5xx bounded retry; 429 header/JSON retry handling; non-HTTPS webhook refusal.
  - Analytics all-up/all-down windows, inclusive window boundary, ongoing incident duration and counts.

### 5.2 Coverage (`pytest --cov`)
- **Total: 91%** (1566 statements, 146 missed).
- `db.py` 97%, `checker.py` 94%, `state_machine.py` 94%, `charts.py` 94%, `data_access.py` 92%, `app.py` 92%, `components.py` 90%, `demo_data.py` 90%, `metrics.py` 89%, `runner.py` 89%, `config.py` 88%, `notifier.py` 88%, `views.py` 85%.

### 5.3 Performance (worst-case 90-day retention)
Benchmark: 6 endpoints × 30 days × 48 intervals = 25,920 checks and 4,320 runs (≈4.19 MB snapshot).

| Operation | Result |
| :-- | :-- |
| Bulk insert (26k checks + 4.3k runs) | 0.33 s |
| Snapshot build (SQLite backup API) | 0.03 s |
| Dashboard snapshot load/validate | 0.12 s |
| 18 metric queries (24h/7d/30d × 6 endpoints) | 0.05 s |
| 30-day history query (1,440 rows) | 0.01 s |
| Demo DB generation (before → after fix) | 19.26 s → 0.97 s |

### 5.4 Runtime Smoke Test
Streamlit `AppTest` executed `dashboard/app.py` against the demo database with **0 exceptions**.

### 5.5 Visual Verification Note
Phase 05 screenshots remain in `docs/screenshots/` (`01-overview.png` … `05-mobile-overview.png`). They were captured and inspected during Phase 05 but were not independently reviewed; preserve them for final publication review. No visual changes were introduced in Phase 06.

## 6. Residual Risks and Accepted Limitations

1. **DNS rebinding:** static validation cannot prevent an approved hostname from resolving to a private address at request time. Endpoint config is operator-controlled; revisit with resolve-then-pin if the config ever becomes untrusted.
2. **Redirects on remote snapshot fetch:** `requests` follows redirects by default for the operator-configured snapshot URL. The payload is still capped at 64 MiB, must be HTTPS at entry, must have a SQLite header, and must pass `integrity_check`. Consider `allow_redirects=False` if the hosting URL is stable.
3. **Query-string secrets:** URLs with sensitive query parameters would be stored in the published snapshot. UI display is sanitized, but the snapshot itself is public by design. Keep secrets out of endpoint URLs.
4. **Disabled endpoints:** an incident that is already `OPEN` when an endpoint is disabled is not auto-resolved. This is intentional to avoid falsifying history.
5. **Analytics cadence:** dashboard metrics assume a 30-minute cadence (`check_interval_minutes` is not propagated to the dashboard). Sample coverage therefore reflects nominal expected intervals, not verified eligibility history.
6. **Duplicate telemetry:** raw check rows are retained even if delivered twice; state transitions are guarded by timestamp, but analytics counts can be inflated by duplicates. This is a data-retention trade-off.
7. **Latency semantics:** `response_time_ms` is time-to-headers, not full body transfer (bodies are intentionally not downloaded).
8. **No authentication:** the dashboard is a read-only public status page by design. There are no write paths, and it must never receive the webhook secret.
9. **Demo durability:** demo generation uses in-memory journal and disabled fsync. A crash during generation may corrupt the demo file; the next run deletes and regenerates it. The real database is unaffected.

## 7. Deployment Recommendations

1. Keep the real `DISCORD_WEBHOOK_URL` in platform secrets only; never pass it to the dashboard process.
2. Enable the VelleLog endpoint only after replacing the placeholder with a verified public health URL.
3. Upgrade `pip` in CI and run `pip-audit -r requirements.txt` on a schedule.
4. Keep retention at ≥30 days; 90 days is the current default.
5. Re-run the Phase 05 visual pass after deployment and obtain the pending independent screenshot review before publication.
6. Add rate/abuse protections only if the deployment platform exposes them cheaply; the app itself has no write surface.
