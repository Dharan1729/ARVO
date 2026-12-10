# Lake & Land Watch — dashboard

React 19 + TypeScript + Vite + MapLibre GL JS. Runtime dependencies: `react`, `react-dom`, `maplibre-gl` only
(charts are hand-written SVG; routing is a 20-line hash router). Production bundle ≈ 88 KB gzip app + 283 KB MapLibre.

## Run
```bash
cd frontend
npm install
npm run dev            # http://localhost:5173 — proxies /api → http://127.0.0.1:8000, /tiles → http://127.0.0.1:3001
npm run build          # static files in frontend/dist (served by nginx: deploy/Dockerfile.web)
```
Override proxy targets with `LLW_API_URL` / `LLW_TILES_URL`. The dev proxy forwards `/tiles` only for a signed-in
user (it asks the API's `/auth/check`, like nginx's `auth_request`). Martin has no host port in the compose stack;
for development publish it on loopback with `docker compose -f docker-compose.yml -f deploy/compose.dev-tiles.yml up -d tiles`. Build-time config (`.env`, see `.env.example`):
`VITE_BASEMAP=osm|esri`, `VITE_API_BASE` (default `/api`), `VITE_TILES_BASE` (default `/tiles`).
The user can also switch basemap in the map legend. Basemaps: OpenStreetMap standard tiles (attribution shown;
respect the OSMF tile usage policy — for production use a self-hosted or commercial OSM tile service) and
Esri World Imagery as **visual reference only** (attributed, labelled; never used as evidence).

Demo logins: see `llw/api/README.md` (password `LLW-demo-2026`, development only).

## Pages
| Route | Content |
|---|---|
| login | username/password → JWT (session storage) + HttpOnly cookie used for chip/photo `<img>` requests. A new tab or bookmark exchanges the cookie for its own token (`GET /auth/session`), so writes work there too |
| `#/queue`, `#/alert/{code}` | **Workspace**: filter bar (district, mandal, status, severity, change type, reverted show/hide/only, month from the data range, search — search also lists matching assets by name / code / HMDA Lake ID / survey no.); left alert queue (severity chips, status badges, reverted badge, "X of Y inside" area, days since first seen, sort, "Load more" paging, multi-select bulk triage/dismiss/assign on visible rows only); centre map (boundaries styled by type: governing solid, buffer dashed, other thin, observed max extent dotted; one point per matching alert coloured by severity, reverted faded, selected alert's polygon in magenta; click → evidence); requests are cancelled when filters change (latest wins); right **evidence panel**: disclaimer, lifecycle action buttons (only transitions the user may perform, from the API), reason-code dialog, review form, field-inspection form with photo upload/geolocation, dossier PDF download, before/after viewer (swipe slider or side-by-side; true colour, land-state classes with legend, SWIR; any observation date), change metrics, water-area time series with no-observation months hatched, governing/buffer provenance, processing provenance, evidence register with SHA-256, lifecycle timeline with field photos |
| `#/asset/{code}` | asset map with all boundaries, TGRAC reference status labelled "TGRAC reference status — not verified", identifiers, every boundary with provenance & legal status (optionally superseded versions), time series, alert history, source-link scores |
| `#/dashboard` | senior view: KPI tiles (open, high, overdue, monitored, coverage, governed area), open alerts by district, ageing, by status, dismissal reasons, district scorecard (click → filtered queue) |
| `#/reports` | monthly report by month/district + PDF download |
| `#/audit` | (AUDITOR/ADMIN) audit events with filters, one-click hash-chain verification |

Map boundaries: uses Martin vector tiles (`/tiles/llw_boundary_tiles`, from `db/migrations/004_api.sql`) when
`/tiles/catalog` lists it, otherwise the API's `/map/boundaries?bbox=` GeoJSON at zoom ≥ 11 (scoped to jurisdiction).
Alerts always come from the API (jurisdiction-scoped).

Accessibility: keyboard-reachable controls, visible focus, severity never colour-only (letter chip + label),
table view for the time series, responsive layouts (≥ 1100 px three columns, tablets stacked, phones single column).
