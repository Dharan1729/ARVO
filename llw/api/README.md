# llw.api — backend for Lake & Land Watch

FastAPI + SQLAlchemy Core (raw PostGIS SQL). Reads what the registry / imagery / ml / change components write;
owns alert status updates, transitions, reviews, inspections, referrals, users (CONTRACTS §5).
**Every alert is a suspected change — not a legal determination**; that disclaimer is in every alert payload,
dossier and report.

## Run (development)
```bash
docker compose up -d db
for f in 004_api 005_change 006_integrity_security; do   # once, existing DB (fresh volumes apply them on start)
  docker compose exec -T db psql -U llw -d llw -v ON_ERROR_STOP=1 -f /docker-entrypoint-initdb.d/$f.sql; done
.venv/bin/python -m pip install python-multipart          # only new dep (multipart uploads)
.venv/bin/python -m llw.api.seed                           # demo users (dev only), jurisdictions = districts in `asset`
.venv/bin/uvicorn llw.api.main:app --reload --port 8000    # OpenAPI: http://localhost:8000/docs
```
With the dashboard: `cd frontend && npm install && npm run dev` → http://localhost:5173 (Vite proxies `/api`, `/tiles`).

### Synthetic fixtures (never mixed with real data)
```bash
.venv/bin/python -m llw.api.dev_fixtures            # creates DB llw_demo (all migrations), loads DEMO-* data + users
LLW_DB_URL=postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw_demo .venv/bin/uvicorn llw.api.main:app --port 8000
.venv/bin/python -m llw.api.dev_fixtures --purge    # remove DEMO rows/files   |  --drop-db  drop llw_demo entirely
```
Fixtures: 6 assets `DEMO-0001..6` in districts "DEMO North/South", cell `DEMO1` with 8 synthetic Sentinel-2 ARD
rasters + land-state products, 24 months of observations (with explicit gaps), 6 alerts `DEMO-ALT-000n` in
different lifecycle states, evidence chips with SHA-256. `--in-place` refuses to run if any non-DEMO asset exists.

### Tests
```bash
.venv/bin/python -m pytest -q tests/test_api_*.py
```
They create a throw-away database `llw_test` (dropped/recreated per session; set `LLW_TEST_DB` to run suites in
parallel) and a temp data dir; the main `llw` DB and `data/` are never touched.

Without `LLW_JWT_SECRET` the dev API signs tokens with a random per-process secret (sessions end on restart); set
the variable to keep sessions across restarts or workers. `LLW_ENV=production` requires it and refuses the
development DB password.

## Demo users (development only — password `LLW-demo-2026`)
| user | role | jurisdiction |
|---|---|---|
| admin | ADMIN | statewide |
| analyst | GIS_ANALYST | all districts present |
| officer | MONITORING_OFFICER | all districts present |
| officer2 | MONITORING_OFFICER | first district only (demonstrates scoping) |
| inspector | FIELD_INSPECTOR | all districts present |
| reviewer | REVIEWER | all districts present |
| senior | SENIOR_VIEWER | statewide |
| auditor | AUDITOR | statewide (read-only + audit) |

## Endpoints (all JSON unless noted; full schema at `/docs`, `/openapi.json`)
| Method & path | Who | Purpose |
|---|---|---|
| GET `/health` | public | liveness, DB, data freshness |
| POST `/auth/login` | public | username/password → JWT (+ HttpOnly cookie for `<img>`/PDF GETs); throttled |
| POST `/auth/login` failures | — | audited as `LOGIN_FAILED`; throttled per username+IP (in-process) and per username across workers (`login_failure` table) |
| GET `/auth/session` (header `X-LLW-Session: 1`) | cookie | new tab / bookmark: exchanges the HttpOnly session cookie for a fresh bearer token of the same session |
| POST `/auth/logout`, GET `/auth/check`, GET `/me` | user | logout (revokes every token of the session server-side: `revoked_session`), proxy auth_request for tiles, identity |
| GET `/stats/overview` | user | alerts by status/severity/district, ageing, overdue, dismissal reasons, assets, coverage last & current month |
| GET `/stats/districts` | user | districts + mandals in scope (filters) |
| GET `/stats/months` | user | alert months in scope and the report month range (month dropdowns follow the data) |
| GET `/assets` | user | filters `district, mandal, cell, kind, has_open_alert, monitoring_state, q, bbox`, `sort`, `limit/offset`, `format=geojson` |
| GET `/assets/{code}` | user | boundaries (typed, governing flag, provenance → source_record/snapshot/data_source, legal instrument), identifiers, source links + scores, reference_status ("TGRAC reference status — not verified"), admin, alerts, obs summary |
| GET `/assets/{code}/timeseries?months=24` | user | per-observation water area / class fractions / valid fraction + per-month OBSERVED/PARTIAL/NONE |
| GET `/assets/{code}/observations` | user | imagery dates for the asset's cell(s) |
| GET `/assets/{code}/observations/{date}/chip.png?product=rgb\|landstate\|swir&alert=` | user | chip rendered from ARD/products, boundary + buffer (+ alert) overlays, disk-cached |
| GET `/map/boundaries?bbox=` | user | current boundaries GeoJSON (map fallback when Martin is unavailable) |
| GET `/alerts` | user | filters `status, severity, district, mandal, month, asset, zone, assignee, q, bbox, open_only, change_type, reverted=include\|hide\|only`; `sort=severity\|newest\|oldest\|area\|confidence` (severity ranks reverted alerts last; area = area inside the governing boundary); `format=geojson` (≤ 1000) or `format=centroids` (one point per alert, ≤ 20 000, for the map); rows include `candidate_state`, `reverted`, `inside_m2`; `total` for paging |
| GET `/alerts/lifecycle` | user | state machine table, roles, dismissal reason codes |
| GET `/alerts/{code}` | user | full evidence package (PRD §10): polygon, area, zone areas, change type, confidence, severity, persistence, governing + buffer boundary with provenance, candidates, evidence items (URLs + SHA-256), transitions, reviews, inspections, referrals, pipeline runs + model versions, allowed next transitions for the caller, disclaimer |
| POST `/alerts/{code}/transition` | role per rule | `{to_status, reason_code, comment, merged_into, assignee, due_at, expected_status}` |
| POST `/alerts/bulk-transition` | role per rule | bulk triage; per-alert results |
| POST `/alerts/{code}/review` | REVIEWER, GIS_ANALYST, MONITORING_OFFICER | review / label feedback |
| POST `/alerts/{code}/inspection` (multipart) | FIELD_INSPECTOR, MONITORING_OFFICER | `lon, lat, visited_at, finding, notes, checklist(JSON), photos[]` (≤ 12; JPEG/PNG/WebP decoded and re-encoded with Pillow, ≤ 40 MP) → `data/evidence/{alert}/field/`, SHA-256, flag > 100 m from centroid; refused on resolved alerts |
| GET `/alerts/{code}/dossier.pdf` | user | dossier PDF with verification code (audited) |
| GET `/dossiers/verify/{code}` | user | resolve a dossier verification code (SA-7); outside the caller's jurisdiction only `valid` + `pdf_sha256` |
| GET `/reports/monthly?month=YYYY-MM&district=` / `/reports/monthly.pdf` | user | new alerts, status changes, closed cases, assets without usable observation, coverage |
| GET `/audit?entity=&entity_id=&actor=&action=&since=` | AUDITOR, ADMIN | audit events (`entity=alert` + code returns the alert's whole history) |
| GET `/audit/verify` | AUDITOR, ADMIN | recompute the hash chain: tampered rows, dangling links, forks, head hash (end of the walked chain, compared with `audit_chain_head`); legacy race forks acknowledged by migration 006's REANCHOR event are reported separately |
| GET `/evidence/{alert_code}/...` | user in jurisdiction | evidence files (traversal-safe) |
| GET `/users?role=&alert=` | ADMIN, MONITORING_OFFICER, GIS_ANALYST | users who can be assigned field work (FIELD_INSPECTOR / MONITORING_OFFICER) in the caller's jurisdiction, or covering `alert` |
| GET `/meta/classes` | user | land-state classes from `config/classes.yaml` |
| GET `/ogc`, `/ogc/conformance`, `/ogc/collections`, `/ogc/collections/{assets\|alerts}[/items[/{id}]]` | user | OGC API – Features core (GeoJSON, `bbox`, `limit/offset`, next links) |

## Alert state machine (`llw/api/lifecycle.py`, docs/04 §4.10)
```
NEW → TRIAGED | MERGED                         (MONITORING_OFFICER, GIS_ANALYST)
TRIAGED → DISMISSED* | NEEDS_HIRES | ASSIGNED_FIELD | MERGED   (*reason code required; also REVIEWER may dismiss)
NEEDS_HIRES → TRIAGED | MERGED
ASSIGNED_FIELD → FIELD_VERIFIED                (FIELD_INSPECTOR, MONITORING_OFFICER)
FIELD_VERIFIED → NO_ENCROACHMENT | AUTHORISED_WORK | SUSPECTED_ENCROACHMENT   (REVIEWER)
SUSPECTED_ENCROACHMENT → REFERRED → ACTION_RECORDED → CLOSED   (REVIEWER / MONITORING_OFFICER; close: REVIEWER)
NO_ENCROACHMENT | AUTHORISED_WORK | DISMISSED → CLOSED
CLOSED → REOPENED → TRIAGED | MERGED
```
ADMIN may perform any allowed transition. Dismissal reasons: CLOUD_SHADOW, MISREGISTRATION, SEASONAL_WATER,
AGRI_CYCLE, AUTHORISED_WORK, BOUNDARY_ERROR, PRE_EXISTING, OTHER (OTHER needs a comment). Not-allowed transitions → 409,
wrong role → 403, missing reason → 422, alert outside jurisdiction → 404 (no existence leak).
Each transition runs in one transaction under `llw.db.tx(actor=username)` with `SELECT … FOR UPDATE`: it updates
`alert.status` (the DB trigger appends a hash-chained `audit_event` with actor, client IP, user agent, reason code
and comment) and inserts `alert_transition` (append-only since migration 006). Reviews, inspections, logins, failed
logins and dossier exports write explicit audit events. MERGED requires an open, non-merged target and refuses
cycles; ASSIGNED_FIELD requires an assignee with a field role whose jurisdiction covers the alert.

**Audit chain (migration 006).** The trigger locks a single `audit_chain_head` row, then assigns `event_id` and
`at`, so concurrent writers can no longer fork the chain; the v2 hash covers every column with a TZ-independent
timestamp. Older v1 rows keep their hashes. The 42 forks the old trigger produced on the pilot database were
not rewritten: a hash-chained `REANCHOR` event lists them, and `verify` accepts only those rows.

## Architecture notes
* `security.current_user` is the single auth dependency (JWT HS256 via stdlib `hmac`, scrypt passwords). Keycloak/OIDC:
  swap `_principal_from_token`; roles/jurisdictions map onto `Principal`. Cookie auth is accepted only for GET/HEAD (CSRF).
* Jurisdiction scoping: each `user_jurisdiction.admin_code` is resolved against `admin_unit` (exact code, else a
  district name, else a unique mandal name) and rows are matched on district/mandal **codes**; unresolved entries
  fall back to an exact district-name match. ADMIN, SENIOR_VIEWER, AUDITOR are statewide. Applied to every list,
  detail, stats, report, OGC and evidence route. Martin vector tiles carry only the registry boundary view, are
  authenticated via nginx `auth_request`, and are not jurisdiction-filtered.
* Chips: rasterio windowed read of the cell ARD (`cell_observation.ard_uri`, fallback `data/ard/{cell}/s2/{date}.tif`)
  or land-state product; cached in `data/cache/api/chips` keyed by source mtime + overlay geometry and the
  resolved alert only (an unknown `?alert=` value reuses the plain chip).
* PDFs: matplotlib only (no system deps). Logging: one JSON line per request with request id and timing;
  `X-Request-ID` and `Server-Timing` headers.
* Stateless: scale with uvicorn workers / replicas (see `deploy/README.md`).

## Files
`main.py` app factory & middleware · `security.py` auth · `lifecycle.py` state machine · `dbutil.py` SQL + audit helpers ·
`common.py` GeoJSON/scoping helpers · `chips.py` chip renderer · `pdf.py` dossier/monthly PDF · `routers/*` endpoints ·
`seed.py` demo users · `dev_fixtures.py` synthetic data · `testing.py` isolated test harness · `settings.py` API settings.
