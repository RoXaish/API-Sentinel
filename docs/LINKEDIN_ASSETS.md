# LinkedIn Publication Assets

Recommended production screenshots for the API Sentinel announcement, in publication order. All images are real captures from the live deployment (`REMOTE · READ-ONLY`) with genuine monitoring data. No incidents were fabricated.

| # | Screenshot | Why it was selected |
| :-- | :-- | :-- |
| 1 | `docs/screenshots/production/01-overview-desktop.png` | The strongest first impression: brand header, live status banner, 3/3 operational services, observed uptime, average response time, and active incidents. Communicates the product instantly. |
| 2 | `docs/screenshots/production/03-service-details-vellelog.png` | Shows meaningful per-endpoint depth for the real VelleLog backend: latency average/p95, sample coverage, consecutive failures, and the latency/failure timeline. Best technical screenshot of the monitoring engine. |
| 3 | `docs/screenshots/production/04-incident-history-desktop.png` | Demonstrates the incident and audit interface with active/resolved/total counters, service/status/time-range filters, and an honest empty state (0 incidents). Proves incident tracking exists without inventing downtime. |
| 4 | `docs/screenshots/production/07-overview-mobile.png` | Proves responsive, public, read-only delivery on a 390 px viewport with no horizontal overflow. Rounds out the portfolio story. |

## Not recommended

- `docs/screenshots/production/02-service-details-desktop.png` — overlaps with #2 but shows less meaningful data.
- `docs/screenshots/production/05-incident-filter-open.png` — same information as #3; only the filter state differs.
- `docs/screenshots/production/06-jump-vellelog-desktop.png` — duplicates the VelleLog detail view in #2.
- `docs/screenshots/production/08-service-details-mobile.png` — redundant with the mobile overview in #4.
- `docs/screenshots/03-incident-history.png` — **synthetic demo data**. If ever used, it must be labelled as a demonstration; it is not used in the recommended set.

## Suggested layout

Post #1 at the top, then #2, #3, and #4 in order. Keep captions short; the accompanying text is in `docs/LINKEDIN_POST.md`.
