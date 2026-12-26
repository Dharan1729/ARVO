# Engineering contracts (read before changing any component)

Every component (registry, imagery, ml, change, api/frontend) **must** follow these interfaces. If you need to change one, update this file in the same change.

## 0. Environment
- Python venv: `.venv` at the repo root (package `llw` installed editable). Run code with `.venv/bin/python -m ...`.
- DB: PostGIS in Docker (`docker compose up -d db`; schema = `001_schema.sql` + `002_registry.sql`, which `python -m llw.registry.cli migrate` applies), DSN from `llw.config.settings().db_url` (`postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw`). Schema: `db/migrations/001_schema.sql`. Add schema changes as new files `db/migrations/0NN_*.sql`, idempotent (`IF NOT EXISTS`), and apply with `docker compose exec -T db psql -U llw -d llw -f /docker-entrypoint-initdb.d/0NN_*.sql`.
- Shared helpers: `llw.config.settings()`, `llw.db.engine()/tx()/start_run()/finish_run()`, `llw.grid.load_pilot_cells()` → `Cell` objects (fixed grid, EPSG:32644, 10 m).
- Reference hardware: Apple M4, 24 GB unified memory, PyTorch MPS. No CUDA required.
- Raw public sources (not in the repository; fetch them with the scripts in `research/`): `research/outputs/raw/*.gpkg` (TGRAC/BaseLayers), `research/outputs/raw/jaldharohar/*.kml`, `research/outputs/hmda_lakes.csv`. See `docs/02-data-source-assessment.md` for what each contains and its quality issues.
- Tests: `tests/test_<component>_*.py`, runnable with `.venv/bin/pytest -q`.

## 1. Classes
`config/classes.yaml` — ids 1..6 = W, WV, V, S, F, I; 0 = ignore. Never hard-code ids elsewhere; load via `llw.ml.classes` (`load_taxonomy()` → `.id_of(code)`, `.code_of(id)`, `.classes`; module constants `llw.ml.classes.W, WV, V, S, F, I, IGNORE`).

## 2. Processing cells & grid
- Pilot cells: `config/pilot_aois.geojson` (C01..C05), loaded by `llw.grid.load_pilot_cells()`.
- Every raster for a cell uses exactly `cell.crs`, `cell.transform`, `cell.width`, `cell.height`. **No other grids.**
- `processing_cell` table is populated by the registry component.

## 3. Data directory layout (`settings().data_dir` = `data/`)
```
data/
  registry/assets_pilot.gpkg                 # registry export: layer 'assets' (governing geom) + 'boundaries'
  ard/{cell_id}/s2/{YYYY-MM-DD}.tif          # Sentinel-2 ARD (see §4)
  ard/{cell_id}/s1/{YYYY-MM-DD}.tif          # Sentinel-1 ARD (see §4)
  labels/{cell_id}/worldcover2021.tif        # weak labels on cell grid, uint8 class ids (0 = ignore), static (annual) cleaned
  labels/{cell_id}/worldcover2021_raw.tif    # ESA WorldCover 2021 v200 codes on the cell grid (provenance)
  labels/{cell_id}/water_freq_2021.tif       # uint8 % of clear 2021 S2 obs with MNDWI>0 (255 = too few obs)
  labels/{cell_id}/s2_2021/{YYYY-MM-DD}_label.tif  # per-date weak label (static + per-date rules; cloud -> 0)
  labels/label_stats.json, labels/label_report.md  # per-class / per-rule pixel counts
  products/{cell_id}/s2/{YYYY-MM-DD}_landstate.tif   # uint8 class id (0 = nodata/masked)
  products/{cell_id}/s2/{YYYY-MM-DD}_prob.tif        # uint8 per-class prob*255, band i = class id i (bands 1..6); untrained classes (F in v1) = 0
                                                     # cell_product.product = 'landstate' / 'landstate_prob'; GeoTIFF tags model_name, model_version, model_version_id
  products/{cell_id}/s1/{YYYY-MM-DD}_water.tif       # uint8 water prob*255
  models/{model_name}/{version}/                     # best.pt, config.yaml, norm_stats.json, metrics.json, model.onnx (+onnx_meta.json),
                                                     # model_card.md, meta.json {model_version_id}, history.csv, splits.json
  baselines/{asset_code}/...                         # change engine
  evidence/{alert_code}/...                          # chips (PNG) for alerts
```
All GeoTIFFs: tiled, DEFLATE, overviews optional, written as COGs where practical (`rasterio` with `driver="COG"` or GTiff tiled).

## 4. ARD formats
**Sentinel-2** `data/ard/{cell}/s2/{date}.tif`
- 11 bands, `uint16`, nodata = 0, band descriptions set:
  `B02,B03,B04,B05,B06,B07,B08,B8A,B11,B12,SCL`
- Bands 1–10: surface reflectance × 10000 **harmonised** (processing-baseline ≥ 04.00 offset removed so values are comparable across 2019–2026). 20 m bands bilinear-resampled to the 10 m cell grid; SCL nearest.
- Same-date granules covering the cell are mosaicked (first valid pixel).
- Tag `acquisition_ids` (comma-separated STAC ids) and `processing_baseline` in GeoTIFF metadata.
- Valid pixel = SCL ∉ {0,1,3,8,9,10} and reflectance > 0.

**Sentinel-1** `data/ard/{cell}/s1/{date}.tif`
- 2 bands `float32` `VV,VH` in **dB** (10·log10 of linear gamma0 RTC), nodata = NaN; tag orbit direction, relative orbit, acquisition ids.

**Imagery clarifications (added by imagery component; see `llw/imagery/README.md`)**
- `cell_observation.collection` is the *sensor key* `'s2'` or `'s1'` (matches the ARD folder); the STAC collection of each granule is in `acquisition.collection` and the ARD tag `stac_collection`.
- S2 harmonisation: after removing the offset, a valid pixel whose reflectance is ≤ 0 is stored as **1** (not 0), so 0 always means nodata. Tag `boa_offset_per_granule` records the offset used per granule and how it was decided.
- S2 dates whose SCL valid fraction < 0.05 get **no ARD file and no `cell_observation` row**; they are listed in `data/ard/{cell}/s2/_skipped.parquet` (`obs_date, acquisition_ids, valid_fraction, reason, run_id`). All their granules are still in `acquisition`. Same for S1 dates with no finite pixels (`s1/_skipped.parquet`).
- S2 co-registration QA (measured, never applied): tags `coreg_ref_date, coreg_dx_px, coreg_dy_px, coreg_peak, coreg_status (ok|insufficient|reference), coreg_flag (|shift|>0.5 px), coreg_n_tiles, coreg_spread_px`; per-cell table `data/ard/{cell}/s2/_coreg.csv`; reference in `_coreg_ref.json`.
- S2 ARD COGs have no internal overviews (DEFLATE, predictor 2, 512 px blocks). Other useful tags: `valid_fraction`, `scl_valid_fraction`, `mosaic_sources`, `stac_collection`.
- Readiness markers: `data/ard/READY_2021_S2`, `READY_S2_ALL`, `READY_S1_ALL` (CSV of counts per cell/year).

## 5. Database ownership (who writes what)
| Table(s) | Writer | Readers |
|---|---|---|
| data_source, source_snapshot, source_record, admin_unit, processing_cell, asset, asset_identifier, asset_source_link, asset_boundary, legal_instrument | **registry** | all |
| acquisition, cell_observation | **imagery** | ml, change, api |
| model_version, cell_product | **ml** (`pipeline_run.kind` = 'LABELS', 'TRAIN', 'INFER') | change, api |
| observation, baseline, change_candidate, alert, alert_candidate, evidence_item | **change** | api |
| alert (status updates), alert_transition, review, field_inspection, referral, app_user, user_jurisdiction | **api** | — |
| pipeline_run, audit_event | everyone (via helpers / triggers) | api |

## 6. Asset codes
`TG-{cell_id}-{nnnn}` for pilot (e.g. `TG-C02-0031`), stable across re-runs (deterministic ordering by source native id).
- *(registry, 2026-11-07)* Stability is enforced through `asset.seed_key` = `'<source_id>:<native_id>'` of the record that created the asset (migration `002_registry.sql`): a re-run re-uses the code of an existing seed; new seeds get the next free number in their cell. Numbering order on a fresh DB: L29 by FID, then L34-seeded by OBJECTID, then BaseLayers-seeded by OBJECTID_1.
- Assets outside pilot cells (scope `state`) are coded `TG-{DISTRICT}-{nnnnn}` (district slug from `admin_unit`, e.g. `TG-RANGAREDDY-00012`); `cell_id` NULL, `monitoring_state` DRAFT.
- Assets are never deleted: an asset a later run no longer produces gets `monitoring_state='RETIRED'`, `valid_to` set, and its current boundaries closed. **Readers must filter `asset.valid_to IS NULL`** (and `asset_boundary.valid_to IS NULL` for current boundaries).
- Governing geometry: `asset.governing_boundary_id` (MAPPED for now). Buffer: the current `BUFFER_DERIVED` row with `derived_from_boundary_id = governing_boundary_id` (lstatus NONE; rule not yet verified against the GO).
- `asset_identifier` rows come only from ACCEPTED links. PROPOSED links (human review) are in `asset_source_link` with score components in `match_detail` (jsonb, migration 002). Schemes: TGRAC_L29_FID, TGRAC_L34_OBJECTID, BASE14_OBJECTID (the service OID `OBJECTID_1`; the `OBJECTID` attribute is not unique), SOI_FID, TGRAC_L31_FID, JD_UNIQUE_ID, HMDA_LAKE_ID, SURVEY_NO.
- `pipeline_run.kind` used by the registry: REGISTRY_SOURCES, REGISTRY_CELLS, REGISTRY_ADMIN, REGISTRY_RECONCILE, REGISTRY_BOUNDARIES, REGISTRY_EXPORT, REGISTRY_ALL.

## 7. Coding standards
- Type hints, docstrings, small modules; CLI entry points as `python -m llw.<component>.<module>`.
- Idempotent re-runs (upsert or skip existing outputs).
- No silent data fixes: log every repair (e.g. `make_valid`) with counts in `pipeline_run.stats`.
- Every pipeline step calls `start_run`/`finish_run`.
- Network: be polite (concurrency ≤ 16 for COG reads from public buckets), retry with backoff.

## 8. Change engine outputs (owner: change; see `llw/change/README.md`)
- Migration `db/migrations/005_change.sql`:
  - `change_candidate` gets new columns: `engine_key`, `track_key` (unique together), `cell_id`, `change_type`
    (FILL|BUILT|AGRI_INGRESS|WATER_LOSS), `confirmed`, `contradicting_obs`, `trajectory_support`,
    `monitoring_month`, `closed_month`, `history`, `updated_at`.
  - Each candidate row is one *tracked* change, updated month by month.
  - `state` takes one of NEW | PERSISTENT | ALERTED | TRANSIENT.
  - `alert` gets new columns: `engine_key`, `track_key`, `cell_id`, `confirmed`, `n_obs_supporting`, `last_seen`,
    `from_class`, `to_class`, `zone_areas`, `candidate_state`. `candidate_state = 'TRANSIENT'` means the change
    reverted after alerting.
  - New table `asset_month_status(asset_id, month, s2_usable_obs, s2_partial_obs, s1_obs, status, …)`:
    - `status` is one of OBSERVED | PARTIAL | S1_ONLY | NO_OBSERVATION;
    - there is one row per monitored asset × month (FR-C9, AC-4);
    - the API should read it, not infer "no change".
  - `baseline.engine_key`.
- Alert codes: `ALR-{YYYY-MM}-{cell_id}-{nnnn}`. `governing_boundary_id` and `monitoring_month` are frozen at
  creation. Only untouched alerts (status NEW, no transition/review/inspection/referral) may be deleted, and only by
  a change-engine re-run. Each such deletion is audited as `DELETE_RERUN`.
- `observation` gets one row per asset × S2/S1 date. The `collection` value comes from
  `settings().stac_s2_collection` / `stac_s1_collection`.
  - `water_area_m2` = open water (W) within the governing geometry. Observed pixels only; never extrapolated.
  - `indices.wet_area_m2` = W + WV.
  - `water_extent` is set only when ≥ 50 % of the governing geometry is valid.
- `evidence_item.kind` values: CHIP_BEFORE, CHIP_AFTER, SWIR_BEFORE, SWIR_AFTER, CLASS_BEFORE, CLASS_AFTER,
  TIMESERIES.
  - `uri` is relative to `data_dir` (`evidence/{alert_code}/*.png`).
  - `meta` holds the stretch, acquisition ids and engine_key.
- Files:
  - `data/baselines/_cache/{cell}/` (compact stacks);
  - `data/baselines/{cell}/{engine_key}/` (envelope GeoTIFFs, `assets/{asset_code}.json`, tracker snapshots).
  - This replaces the `baselines/{asset_code}/` placeholder in §3, because baselines are per pixel and therefore
    per cell.
- Config: `config/change.yaml`. Every value in it is an uncalibrated pilot heuristic.
- Change-engine readers filter `asset.valid_to IS NULL` and `asset_boundary.valid_to IS NULL`.
- Partial coverage:
  - assets whose geometry extends beyond their cell's grid are clipped to the grid;
  - the governing-area share inside the grid is stored in `alert.asset_coverage`, `asset_month_status.asset_coverage`
    and `observation.indices.asset_coverage` (the last only when < 1), and in the baseline asset stats;
  - partial assets are also listed in the run stats (`geometry.partially_covered_assets`);
  - observation status, valid fraction and areas refer to the in-grid part only;
  - an alert summary states explicitly when the asset was only partly analysed.

## 9. API / dashboard (owner: api; see `llw/api/README.md`, `frontend/README.md`)
- Migration `db/migrations/004_api.sql` (idempotent): `alert_audit()` now treats an empty `llw.actor` as unset (pooled
  connections keep a blank GUC after `SET LOCAL`) and records `client_ip` / `user_agent` from `llw.client_ip` /
  `llw.user_agent` when set; read-path indexes; view `llw_boundary_tiles` (current boundaries + `is_governing`, `btype`)
  published by Martin for the map. Hash formula of `audit_event` unchanged.
- Writes by the API: `alert.status/assignee/due_at/merged_into/updated_at` (only via the lifecycle in
  `llw/api/lifecycle.py`, inside `tx(actor=username)` with `SELECT … FOR UPDATE`), `alert_transition`, `review`,
  `field_inspection` (+ `evidence_item` kind `FIELD_PHOTO`, files under `data/evidence/{alert_code}/field/`),
  `app_user`, `user_jurisdiction`, explicit `audit_event` rows (LOGIN, review/inspection CREATE, `alert_dossier` EXPORT,
  `asset_source_link` DECISION).
- **Registry review**: `POST /assets/{code}/source-links/{source_record_id}/decision` sets `asset_source_link.decision`
  to ACCEPTED/REJECTED with `decided_by` = analyst username and `decided_at`. **The registry must preserve rows whose
  `decided_by` is a human (not the pipeline) on re-runs**, and derive identifiers from them.
- Reads expected from other components:
  - `alert.severity_label` ∈ {HIGH, MEDIUM, LOW, INFO} (case-insensitive); queue is sorted by it, then `severity`.
  - `evidence_item.uri` relative to `data_dir` (also accepted: absolute path under `data_dir`, `file://`); served at
    `/api/evidence/{alert_code}/…` after a jurisdiction check.
  - Per-month observation status from `asset_month_status` when a row exists, else inferred from `observation`
    (`valid_fraction ≥ settings().min_valid_fraction`). S1 observations are recognised by collection name containing
    `sentinel-1`/`s1` and kept off the optical water-area line.
  - Chips are rendered from `cell_observation.ard_uri` (bands named per §4) and `cell_product` (`product='landstate'`),
    falling back to the §3 paths.
- Jurisdiction: `user_jurisdiction.admin_code` holds district/mandal **codes or names**; matched case-insensitively against
  `asset.district_code/district_name/mandal_code/mandal_name` (and `alert.district_code/mandal_code`).
- Test/demo isolation: `llw.api.dev_fixtures` writes only `DEMO-*` rows, by default into a separate database `llw_demo`;
  API tests use a throw-away database `llw_test`. Never load fixtures into the main `llw` database.
