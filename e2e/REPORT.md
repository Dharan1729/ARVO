# Lake & Land Watch end-to-end QA report

_Run: 2026-11-08. Playwright suite in `e2e/` with 93 tests across 12 spec files._

> **Read this first.** Sections 1–6 record the first QA pass, before fixes. The blocker, major, minor and security
> findings were then fixed, and §7 has the re-run: **93 passed, 0 failed**. Alerts are described without lake names
> or alert codes, because they are unverified suspected changes. Run outputs (screenshots, PDFs, result files) are
> generated locally by the suite and are not in the repository.

The tests ran against an isolated copy of the database (`llw_e2e`), served by a separate API (:8011), web front end (:5174) and Martin tile server (:3011). The real `llw` database was only read with SELECTs.

- **Result of the final full run:** 92 passed and 1 failed. The failure is a flaky timeout caused by machine load (load average about 10); the same test passes alone in 5.3 s.
- **One deliberate expected-fail** documents a real bug (M1).
- **Where the outputs are:**
  - `artifacts/` (results, HTML report, downloaded PDFs) and `screenshots/`, both created by a local run and not committed.

Anything marked *(inference)* is the tester's interpretation. Everything else comes from tests, the API or SQL.

## 1. Verdict

**Fine for a guided demo. Not ready for real officers to work the queue.**

What works well:
- Login, roles and jurisdiction scoping. `officer2` sees only Hyderabad's 10 alerts everywhere except in the vector tiles.
- The full alert lifecycle, with the correct role required for each step.
- Audit attribution of every action.
- The evidence panel, the dossier and monthly PDFs with verification codes, the OGC endpoints, and the registry link review.
- API speed in the tens of milliseconds; the one exception is the map GeoJSON at about 0.9 s.
- Zero console errors on any page.

Blockers:
1. **The audit "Verify" button reports "Integrity problem detected" on data nobody has touched.** There are 42 chain forks, and the real `llw` database has the same 42. They come from concurrent `llw.change` pipeline inserts, not from tampering, but in a demo they look like tampering.
2. **The queue misleads about what an alert means.**
   - The #1 alert reads "Inside governing, 5.24 ha", but only 8 % of it (4,355 m²) is inside the lake boundary.
   - 250 of the 792 inside-governing alerts are less than 50 % inside.
   - 636 of 1,251 alerts (51 %) later reverted (TRANSIENT). They still stay NEW and open, 222 of them are still High, and nothing in the queue marks them.
3. **Stale-response race in the queue.** Changing filters quickly can show results for the old filter, for example a Hyderabad filter showing 1,251 statewide rows.

## 2. Feature status (PASS 25 · PARTIAL 15 · FAIL 3 · NOT IMPLEMENTED 6)

### PASS
- **Authentication**
  - Login and logout work for all 8 roles, and each role sees the right navigation.
  - Error messages are generic, so they don't reveal which usernames exist.
  - The session survives a page reload.
  - Missing, tampered, expired and `alg=none` tokens all get 401.
  - 14 forbidden role/endpoint combinations correctly return 403.
- **Jurisdiction scoping.** It holds across the queue, map data, alert detail (404 outside scope), evidence files, dossiers, stats, reports, OGC, assets, boundaries, source links and transitions.
- **Alert queue**
  - The count matches the database (1,251).
  - All 5 sort orders work.
  - The district, mandal, status and severity filters work.
  - The empty state works.
  - Bulk triage and bulk dismiss work, and per-alert failures in bulk actions are reported.
- **Map**
  - Both basemaps (OSM and Esri) work.
  - Boundaries are styled by type.
  - The GeoJSON fallback kicks in when tiles fail.
  - Click-to-select, zoom and pan work.
- **Evidence**
  - The evidence panel and the legal disclaimer display correctly.
  - The before/after viewer works in swipe and side-by-side modes, with class maps plus legend and SWIR.
  - Chips for any date are generated on demand in 22 ms.
- **Lifecycle**, walked through end to end in the UI:
  - NEW → TRIAGED → NEEDS_HIRES → ASSIGNED_FIELD → inspection with a photo → FIELD_VERIFIED → review → SUSPECTED_ENCROACHMENT → REFERRED → ACTION_RECORDED → CLOSED.
  - REOPENED → DISMISSED.
  - The NO_ENCROACHMENT, AUTHORISED_WORK and MERGED branches.
  - Illegal transitions get 409, 422 or 415 as appropriate.
  - A status changed by another user at the same time shows a 409.
- **Audit**
  - Every action records the right actor and an IP address.
  - The database blocks UPDATE and DELETE on the audit log.
- **Reports**
  - The dossier PDF is 2 pages and generates in about 0.8 s.
  - The verify endpoint's SHA-256 matches the PDF, and the export itself is audited.
  - The monthly report page and PDF KPIs match the database, and the 176 assets with no observation are listed.
- **Overview and asset pages**
  - The overview KPIs match the database.
  - Clicking through from the overview carries its filters into the queue.
  - The asset page works.
- **Registry link review.** All 562 PROPOSED links are shown, and accept/reject decisions persist and are audited.
- **OGC API Features.** Responses are valid GeoJSON, `numberMatched` and the next-page links work, and bbox counts match SQL.

### PARTIAL
- The `#/review` page opens for any role if you type the URL, and `/users` is open to every role.
- Dossier verification ignores jurisdiction.
- The month filter offers only the last 18 months, so 864 alerts from 2023-05 to 2025-02 can't be selected.
- Search ignores source IDs, even though the placeholder text promises it.
- The map is capped at 1,000 features, so 241 open alerts are silently missing.
- The TRANSIENT (reverted) flag appears only in the evidence panel header.
- The time-series chart is fixed to the last 24 months.
- The model name shows as "—" in provenance.
- Uploaded photos aren't checked to be real images.
- Any user can be assigned field work.
- "Overdue" always shows 0.
- The audit view shows only the newest 300 events.
- Dashboard ageing uses the date data was loaded, not the detection date.
- On tablet, the evidence panel sits below the fold.
- On a phone, the evidence panel starts about 13,850 px down the page.
- Accessibility: axe finds colour-contrast and labelling violations on every page except login.
- Focus doesn't move into dialogs when they open.

### FAIL
- **New tab session.** The UI appears logged in, but the first save returns 401 and the user is logged out silently.
- **Vector tiles**
  - They aren't jurisdiction-filtered.
  - Through the dev proxy they need no login.
  - Martin publishes 14 tables, including `alert`, `field_inspection`, `evidence_item` and `review`.
- **Queue reach.** Only 200 of the 1,251 alerts can be reached, because there is no paging.
- **Audit hash-chain verify.** It fails on data nobody has modified.

### NOT IMPLEMENTED
- Filters for change type, zone, cell and reverted status.
- Map layer toggles and status colouring (FR-D1).
- Referral records with authority, reference and outcome (FR-R5).
- A dossier-verification page in the UI.
- A per-asset timeline dossier (J5).
- CSV, KML and Shapefile exports.

## 3. Bugs

### Blockers

**B1. The audit chain reports integrity failure on unmodified data.**
- **Repro:** log in as `auditor`, open the audit trail and click Verify. The result is `ok=false` with 42 forks, all by actor `llw.change`.
- **Likely cause:** `db/migrations/001_schema.sql:418-419`. The trigger takes the advisory lock, but under READ COMMITTED it then reads the latest hash from a snapshot taken before the lock, so concurrent inserts chain to the same predecessor *(inference)*.

**B2. The zone, area and summary overstate how much of an alert is inside the lake.**
- **Example:** the top-ranked alert shows "Built · 5.24 ha · Inside governing". Only 4,355 m² is inside; its own `zone_areas` puts 44,400 m² in ADJACENT_OUTER.
- **Scale:** 250 of 792 inside-governing alerts are less than 50 % inside, and 136 are less than 20 % inside.
- **Code:** `llw/change/alerts.py:94-108` and the ranking.

**B3. Reverted (TRANSIENT) alerts are presented as live, open, high-severity cases.**
- **Scale:** 636 alerts; 64 of the top 200 rows in the queue carry no indicator.
- **Code:** the list API (`llw/api/routers/alerts.py:83-95`) omits `candidate_state`, so `AlertQueue.tsx` can't show it. The PDFs never mention it either.

### Major

**M1. Stale-response race.**
- **Repro:** set Status to "All statuses", then immediately set District to Hyderabad. The queue shows 1,251 rows statewide.
- **Code:** `Workspace.tsx:23-28` and `ReportsPage.tsx:23` have no request cancellation.

**M2. Queue and map limits hide data.**
- **Code:** `Workspace.tsx:26-27` caps the queue at 200 and the map at 1,000.
- **Effect:** 1,051 alerts can't be reached from the queue, and 241 open alerts are missing from the map.
- **Cost:** the map GeoJSON is 3.3 MB and takes about 0.9 s.

**M3. Month dropdowns are based on calendar months, not the data range.** See `FilterBar.tsx:55` and `ReportsPage.tsx:29`.

**M4. The time-series chart window is fixed to the last 24 months.**
- **Code:** `EvidencePanel.tsx:101`.
- **Effect:** for alerts from 2023–24, the change falls off the chart.

**M5. Vector tile leak.**
- **Dev:** an anonymous `/tiles/alert/...` request returns 200 with statewide data.
- **Production:** nginx (`deploy/nginx.conf:37-39`) checks only that the user is logged in, not their jurisdiction.
- **Scope:** Martin auto-publishes every PostGIS table.

**M6. Mobile layout pushes the evidence panel about 13,850 px down the page.**

**M7. A new tab or bookmark loses work on the first save.** The token lives in sessionStorage (`frontend/src/api.ts:4,50`), and the cookie is accepted only for GET (`llw/api/security.py:149`).

**M8. The model version isn't linked into alert provenance.** Only the CHANGE run is listed there (`alerts.py:212-219`).

**M9. The summary's "first seen" contradicts the stored `first_seen` on 121 alerts.**
- **Example:** one alert has a summary saying 2025-06-01 against a stored value of 2023-06-12.
- **Code:** `llw/change/alerts.py:103-108` *(inference)*.

### Minor
1. Alert age and dashboard ageing use the date data was loaded (`alerts.py:87`, `stats.py:59-61`).
2. Severity dots on the asset page are uncoloured, because "High" doesn't match the "HIGH" colour key (`assets.py:143`).
3. Any active user can be assigned field work (`alerts.py:293`).
4. Non-image bytes are accepted as field photos (`alerts.py:388`).
5. A source link that has already been decided can be decided again (`reconcile.py:68`).
6. `/users` is open to every role (`maplayers.py:33`).
7. Dossier verification ignores jurisdiction (`audit.py:103`).
8. The `#/review` route isn't role-gated (`App.tsx:58`).
9. Failed logins aren't audited, and a token still works after logout.
10. Reason codes and comments aren't in the hash-chained audit payload.
11. The audit view is capped at 300 events.
12. An empty reason code is caught only by native browser validation.
13. The axe accessibility violations listed under PARTIAL.
14. Alert polygons are pixel-speckled, which makes them hard to click.
15. 41 alerts without stored chips fall back to an unrelated 2019 vs 2026 image pair.
16. One asset has 108 alerts, so duplicate merging (FR-C8) looks weak *(inference)*.

## 4. Result quality

The tester reviewed 12 alerts: the top 3, one of each type × state combination, and one from C04. The judgements below are from reading 10 m Sentinel-2 imagery *(inference)*.

| Alert | Type / state | Judgement |
|---|---|---|
| Alert 1 (top ranked) | BUILT | Weak. 92 % of it is outside the boundary, the before/after images are from different seasons, and it was first seen at the start of the monitoring window, so the change is likely pre-existing. |
| Alerts 2 and 3 | BUILT | Inconclusive. Both are urban lakes with surroundings that were already built up. |
| Alert 4 | FILL | **Clearly supported.** New structures are visible. |
| Alert 5 | BUILT | Inconclusive; there is cloud in the before image. |
| Alert 6 | BUILT | Plausible, but the after image is hazy. |
| Alert 7 | FILL | No visible fill. |
| Alert 8 | WATER_LOSS | Contradicted: the lake is full in both images. |
| Alert 9 | AGRI | The after image is only 32 % valid, it shows aquatic vegetation rather than cultivation, and there are 97 contradicting observations. |
| Alert 10 | BUILT / TRANSIENT | False positive: "built-up" inside a lake full of water, yet still High and open. |
| Alert 11 | AGRI / TRANSIENT | The change is V → V, i.e. no change. |
| Alert 12 | WATER_LOSS / TRANSIENT | The lake is full in both images, yet the summary says "still present after wet-season refill". |

**Overall: about 2 of 12 are clearly supported, about 4 are inconclusive, and about 6 are unsupported or contradicted.**

- **Ranking:** not sensible. Confidence and severity are 1.0 on polygons that are mostly outside the boundary.
- **Season mismatch:** 197 of 1,210 image pairs mix monsoon and dry-season images.
- **Image gap:** the mean gap between the before and after images is 1,333 days.
- **Weak alerts still raised:** 192 alerts have more contradicting than supporting observations.
- **Wording:** "V → I" is cryptic for officers.

## 5. Improvements (prioritised)

**Must fix before the demo**
1. Fix the audit-chain trigger by re-reading the latest hash after taking the lock, then re-chain the existing rows or explain the historical forks.
2. Handle reverted alerts:
   - show a badge in the queue and on the map;
   - exclude them from the open/high counts;
   - add a filter for them;
   - mention reversion in the dossier;
   - stop the "still present" wording once a track reverts.
3. Lead with the area inside the boundary ("X of Y m² inside"), assign the zone by area share, and rank on the inside area.
4. Use an AbortController (latest request wins) in `Workspace.tsx` and `ReportsPage.tsx`.
5. Add queue paging, and show a notice or clustering when the map is truncated.

**Should do**
6. Build the month dropdowns from the data range.
7. Centre the time-series chart on `first_seen`.
8. Restrict Martin to `llw_boundary_tiles` and require auth on `/tiles` in dev too.
9. Add the model version to provenance and the dossier.
10. Make the session work across tabs, or show "session expired" instead of logging out silently.
11. Make the evidence panel full-screen on narrow screens.
12. Use same-season before images and label the season on each image.
13. Add filters for type, zone and cell.
14. Base ageing on the detection date, and derive SLA due dates from a rule.
15. Add referral records (FR-R5), and put reason codes and comments in the hash-chained audit payload.

**Nice to have**
16. Plain-language class names and confidence labels.
17. Smoothed polygons.
18. A dossier-verification UI page and audit paging.
19. Validation for assignee roles and photo content, state checks on link decisions, and a restricted `/users`.
20. Accessibility fixes: contrast, accessible names and dialog focus.
21. Outcome rates and area-protected KPIs (FR-D7).

## 6. How to re-run

```bash
# 1. Recreate the isolated database (Postgres on host port 5433)
docker compose exec -T db createdb -U llw llw_e2e
docker compose exec -T db sh -c "pg_dump -U llw llw | psql -q -U llw llw_e2e"

# 2. Rebuild e2e/.data:
#    hard-link data/evidence/<code>/* into e2e/.data/evidence/<code>/ (the evidence route rejects symlinks)
#    symlink the other data/ subfolders

# 3. Start the API
LLW_ENV=dev LLW_DB_URL=postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw_e2e \
  LLW_DATA_DIR=$PWD/e2e/.data LLW_LOGIN_MAX_FAILURES=1000 \
  .venv/bin/uvicorn llw.api.main:app --port 8011

# 4. Start Martin
docker run -d --name llw_e2e_martin --network arvo_default -p 3011:3000 \
  -e DATABASE_URL=postgresql://llw:llw_dev_pw@db:5432/llw_e2e \
  ghcr.io/maplibre/martin:2.1.0 --listen-addresses 0.0.0.0:3000

# 5. Start the front end
cd frontend && LLW_API_URL=http://127.0.0.1:8011 LLW_TILES_URL=http://127.0.0.1:3011 npx vite --port 5174 --strictPort

# 6. Run the suite (about 15 minutes with 1 worker)
cd e2e && npx playwright test

# 7. Read the results
python3 findings.py
npx playwright show-report artifacts/html
```

- **Re-runnable:** the tests that change data pick untouched NEW alerts each run.
- **SQL checks:** they go through `e2e/sqlq.py`, which connects to `llw_e2e` only.
- **State left behind in `llw_e2e`:** about 30 alerts moved through the lifecycle, 4 link decisions and about 500 audit events. Test photos are in `e2e/.data`.

## 7. Re-run after fixes (2026-12-10)

Sections 1–6 describe the 2026-11-08 run and its evidence, which is kept unchanged. After the blocker, major,
minor and security fixes (git log from `ce57bc4` onwards), the suite was updated so that every test that had
documented a now-fixed bug asserts the fixed behaviour instead (for example, the M1 expected-fail is now a normal
test, the 200-row cap test checks "Load more", and the audit verify test expects "Chain intact" with 42
acknowledged legacy forks).

- **Result: 93 passed, 0 failed** (3.2 min, 1 worker).
- **Stack:** `llw_e2e` re-cloned from `llw` after the alert regeneration and migration 006 (1,344 alerts), API :8011,
  Vite :5174, Martin :3011 started with `deploy/martin.yaml` as the read-only role `llw_tiles`.
- **How to re-run (changes to §6):** start the API with `LLW_JWT_SECRET=<any ≥ 32 chars>` and
  `LLW_LOGIN_USER_MAX_FAILURES=1000`, export the same secret as `LLW_E2E_JWT_SECRET` for the suite (the expired-token
  test signs with it), apply `db/migrations/006_integrity_security.sql` to `llw_e2e`, and start Martin with
  `-e DATABASE_URL=postgresql://llw_tiles:llw_tiles_dev_pw@db:5432/llw_e2e -v $PWD/deploy/martin.yaml:/config/martin.yaml:ro ghcr.io/maplibre/martin:2.1.0 --config /config/martin.yaml`.
