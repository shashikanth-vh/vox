# Probe42 script: alignment with Annexure C workflows

Report on the changes made to `tools/probe42/probe42_company_intel.py` so that it follows Probe42's
published call sequences ("1. API Workflow for Base API" and "2. API Workflow for Comprehensive API").

## Diagram step → script behaviour

| Diagram step | Script before | Script now |
|---|---|---|
| Search Entities API `GET /entities` (by company or LLP name) | Guessed `/companies?filters=` on probe_lite; failed with "Missing Authentication Token" | `GET /entities`, tries `filters={"nameStartsWith":…}` then `name=`; result gives CIN / LLPIN / PAN |
| CIN / LLPIN or PAN into Data Status API | Called base-details first, datastatus second | **Data Status is the first call** for every identifier; PAN resolved to CIN from its response or from base-details |
| `last_base_updated` → "Data Update Required?" | Not evaluated | `decide_base_update`: update when older than `--base-max-age-days` (30) or missing |
| If Yes → `POST update-basedata` → Request ID → wait 1 minute → Get Update Status → Fulfilled / Requested loop | Not implemented | Implemented; polls every `--base-poll-every` (60 s) up to `--base-max-wait` (900 s) |
| If No → fetch Base Details instantly | Fetched always | Same, with the decision recorded as "NO - fetch instantly" |
| `last_details_updated` (1) and `last_fin_year_end` (2) → "Data Update Required?" | Only (1), and only when `--max-age-days` was passed | Both rules always evaluated: (1) older than `--details-max-age-days` (90) or missing; (2) `last_fin_year_end` behind the latest FY whose AOC-4 should be filed (FY end + 213 days) |
| If Yes → `POST update` → Request ID → wait 2 hours → Get Update Status | Blocked and polled for at most 10 minutes | **Async by default**: request saved to `.probe42_pending_<id>.json`, run exits 3; the next run resumes from get-update-status. `--wait-mode poll` blocks with 5-minute polls up to 2 hours |
| Status Cancelled (company in-active) → END | Treated as timeout | Recognised: run ends with exit 1 and the reason "update cancelled by Probe42 (company in-active)". In-active companies are not even requested unless `--refresh` is passed |
| Status Fulfilled → Comprehensive Details API | Implemented | Same, also on resume |
| Status Requested → loop | Implemented (short) | Poll mode loops; async mode defers to the next run |

## New flags

| flag | purpose |
|---|---|
| `--base-max-age-days N` | threshold for `last_base_updated` (default 30) |
| `--details-max-age-days N` (alias `--max-age-days`) | threshold for `last_details_updated` (default 90) |
| `--wait-mode async|poll|none` | how to wait for a comprehensive update (default async) |
| `--base-poll-every`, `--base-max-wait` | base update polling (defaults 60 s, 900 s) |
| `--poll-every`, `--max-wait` | comprehensive polling in poll mode (defaults 300 s, 7200 s) |
| `--refresh`, `--refresh-base`, `--no-update` | force or suppress update requests |
| `--run-report` / `--no-run-report` | Markdown run report next to the JSON (on by default with `-o`) |

Defaults live in `endpoints.json` under `workflow`, so operations can tune them without touching code.

## Output additions

- `workflow`: ordered list of `{step, decision, reason}` for every Annexure C decision point.
- `base_update_request`, `base_update_status`, `update_request`, `update_status` sections with request ids and poll history.
- `<output>_report.md`: human-readable run report (decisions, data-status dates, sections, summary, every URL).

## Verification

Tested against a local mock that reproduces the spec responses:

| scenario | expected per diagram | observed |
|---|---|---|
| Fresh company (dates within thresholds) | datastatus → base-details → comprehensive-details, no updates | 3 calls, both decisions "NO - fetch instantly", exit 0 |
| Stale base and stale details, async mode | update-basedata → poll → base-details; update → exit 3; re-run → FULFILLED → comprehensive | first run exit 3 with pending file; second run resumed, fetched, exit 0, pending file removed |
| Never probed, poll mode | update → poll → FULFILLED → comprehensive | 6 calls, exit 0 |
| In-active company with `--refresh`, poll mode | update → CANCELLED → END | exit 1, reason recorded, no comprehensive fetch |
| Name search | `/entities` → CIN | `filters` style rejected by mock, `name` style accepted, CIN resolved |
| `--dry-run` | prints the plan without calling | URL plan and decisions printed |

Not yet verified against the live API: the exact query parameter accepted by `/entities` (the diagram shows the path
only). The script tries both documented styles and records which one worked in `resolution.steps`.

## Open items

1. Confirm the `/entities` query parameter with Probe42 (or from the Explore API page) and, if different, add it to
   `search.entities.query_styles` in `endpoints.json`.
2. Decide the operational thresholds: 30 days for base data and 90 days for comprehensive data are defaults, not
   Probe42 guidance. For credit decisions a stricter `--details-max-age-days 30` is reasonable.
3. Credits: every `update` and `comprehensive-details` call consumes credits; the datastatus-first design avoids
   unnecessary ones, and `--mode base` or `--no-update` can cap spend during testing.
