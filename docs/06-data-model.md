# Deliverable 6 — Database & Data Model

**[PROPOSED]** PostgreSQL 16 + PostGIS 3.4 (+ pgSTAC for the imagery catalogue). Geometries stored in EPSG:4326; metric computations via `ST_Transform(geom, 32644)` (UTM 44N) or `geography`. Every table has `created_at`, `created_by`; mutable business tables are **versioned** (supersede, never overwrite) and every mutation emits an `audit_event`.

---

## 6.1 Design principles
1. **Provenance first** — every geometry traces to a `source_record` (or to a human edit with justification).
2. **Semantics in types** — boundary meaning is an enum, never inferred from which table a polygon sits in.
3. **Observed ≠ legal** — observed water extent lives in `observation`/`water_extent`, never in `asset_boundary` legal types.
4. **Immutable evidence** — imagery and chips referenced by URI + SHA-256; object storage with retention lock.
5. **Reproducibility** — every detection references `pipeline_run` (code version, model version, params hash, input acquisitions).

## 6.2 Entity-relationship overview

```mermaid
erDiagram
  DATA_SOURCE ||--o{ SOURCE_SNAPSHOT : "retrieved as"
  SOURCE_SNAPSHOT ||--o{ SOURCE_RECORD : contains
  SOURCE_RECORD ||--o{ ASSET_SOURCE_LINK : "matched by"
  ASSET ||--o{ ASSET_SOURCE_LINK : has
  ASSET ||--o{ ASSET_BOUNDARY : has
  SOURCE_RECORD ||--o{ ASSET_BOUNDARY : "derived from"
  LEGAL_INSTRUMENT ||--o{ ASSET_BOUNDARY : "gives force to"
  ASSET ||--o{ ASSET_IDENTIFIER : "known as"
  ASSET ||--o{ ASSET_PARCEL_LINK : "overlaps"
  CADASTRAL_PARCEL ||--o{ ASSET_PARCEL_LINK : ""
  ADMIN_UNIT ||--o{ ASSET : "located in"
  ACQUISITION ||--o{ OBSERVATION : "observed in"
  ASSET ||--o{ OBSERVATION : "observed"
  ASSET ||--o{ BASELINE : "has"
  PIPELINE_RUN ||--o{ OBSERVATION : produced
  PIPELINE_RUN ||--o{ CHANGE_CANDIDATE : produced
  MODEL_VERSION ||--o{ PIPELINE_RUN : "used in"
  ASSET ||--o{ CHANGE_CANDIDATE : "on"
  CHANGE_CANDIDATE }o--|| ALERT : "aggregated into"
  ALERT ||--o{ EVIDENCE_ITEM : has
  ALERT ||--o{ ALERT_TRANSITION : lifecycle
  ALERT ||--o{ REVIEW : reviewed
  ALERT ||--o{ FIELD_INSPECTION : inspected
  FIELD_INSPECTION ||--o{ EVIDENCE_ITEM : "photos"
  ALERT ||--o{ REFERRAL : referred
  APP_USER ||--o{ ALERT_TRANSITION : performs
  APP_USER }o--o{ ADMIN_UNIT : "jurisdiction"
  AUDIT_EVENT }o--|| APP_USER : by
```

## 6.3 DDL (core, abridged)

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------- Enumerations ----------
CREATE TYPE asset_kind      AS ENUM ('LAKE','TANK','KUNTA','POND','RESERVOIR','CHECK_DAM','NALA','GOVT_LAND','OTHER');
CREATE TYPE boundary_type   AS ENUM (
  'MAPPED',              -- digitised waterbody outline (e.g. TGRAC L29) – no legal force by itself
  'FTL_PRELIMINARY',     -- preliminary FTL notification
  'FTL_FINAL',           -- final FTL notification
  'BUFFER_NOTIFIED',     -- buffer as notified
  'BUFFER_DERIVED',      -- buffer computed by rule from an FTL/mapped boundary (no legal force)
  'CADASTRAL_SHIKAM',    -- revenue survey parcel(s) recorded as waterbody/shikam
  'GOVT_PARCEL',         -- government land parcel (non-water)
  'OBSERVED_MAX_EXTENT'  -- max observed water extent over a stated period (analytical, never legal)
);
CREATE TYPE legal_status    AS ENUM ('NONE','PRELIMINARY','FINAL','DISPUTED','SUPERSEDED','UNKNOWN');
CREATE TYPE alert_status    AS ENUM ('NEW','TRIAGED','NEEDS_HIRES','ASSIGNED_FIELD','FIELD_VERIFIED',
  'NO_ENCROACHMENT','AUTHORISED_WORK','SUSPECTED_ENCROACHMENT','REFERRED','ACTION_RECORDED',
  'DISMISSED','MERGED','CLOSED','REOPENED');
CREATE TYPE zone_class      AS ENUM ('INSIDE_GOVERNING','INSIDE_BUFFER','ADJACENT_OUTER','OUTSIDE','BOUNDARY_UNCERTAIN');

-- ---------- Sources & provenance ----------
CREATE TABLE data_source (
  source_id      text PRIMARY KEY,               -- e.g. 'TGRAC_TIS_L29', 'HMDA_LAKES_PORTAL', 'JAL_DHAROHAR_2018'
  publisher      text NOT NULL,
  endpoint_url   text,
  licence_note   text,                            -- verbatim terms or 'none published'
  authority_level text CHECK (authority_level IN ('LEGAL','OFFICIAL_REFERENCE','DERIVED','THIRD_PARTY')),
  notes          text
);

CREATE TABLE source_snapshot (                    -- one retrieval of a source
  snapshot_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id      text REFERENCES data_source,
  retrieved_at   timestamptz NOT NULL,
  method         text,                            -- 'arcgis_rest_oid_paging', 'manual_upload', ...
  raw_uri        text,                            -- object-storage URI of raw dump
  raw_sha256     text,
  record_count   int,
  server_count   int                              -- count reported by source, for completeness check
);

CREATE TABLE source_record (                      -- immutable copy of each source feature
  source_record_id bigserial PRIMARY KEY,
  snapshot_id    uuid REFERENCES source_snapshot,
  native_id      text NOT NULL,                   -- e.g. FID / LakeID / unique_id
  attributes     jsonb NOT NULL,                  -- verbatim attributes
  geom           geometry(Geometry, 4326),
  geom_valid     boolean GENERATED ALWAYS AS (ST_IsValid(geom)) STORED,
  content_sha256 text NOT NULL,
  UNIQUE (snapshot_id, native_id)
);
CREATE INDEX ON source_record USING gist (geom);

-- ---------- Canonical assets ----------
CREATE TABLE asset (
  asset_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  asset_code     text UNIQUE NOT NULL,            -- human-readable, e.g. 'TG-RRD-SHB-000123'
  kind           asset_kind NOT NULL,
  primary_name   text,
  name_te        text,                            -- Telugu
  district_code  text, mandal_code text, village_code text, ulb_code text,
  governing_boundary_id bigint,                   -- FK added below
  governing_reason text,
  monitoring_state text CHECK (monitoring_state IN ('DRAFT','MONITORED','PAUSED','RETIRED')) DEFAULT 'DRAFT',
  priority       smallint DEFAULT 3,              -- 1 = highest
  valid_from     timestamptz NOT NULL DEFAULT now(),
  valid_to       timestamptz,                     -- versioning
  superseded_by  uuid REFERENCES asset
);

CREATE TABLE asset_identifier (                   -- all external IDs (TGRAC FID, HMDA LakeID, census unique_id, survey nos.)
  asset_id       uuid REFERENCES asset,
  scheme         text,                            -- 'TGRAC_L29_FID','HMDA_LAKE_ID','JD_UNIQUE_ID','SURVEY_NO'
  value          text,
  source_record_id bigint REFERENCES source_record,
  PRIMARY KEY (asset_id, scheme, value)
);

CREATE TABLE asset_source_link (                  -- reconciliation result
  asset_id       uuid REFERENCES asset,
  source_record_id bigint REFERENCES source_record,
  match_method   text,                            -- 'auto_iou','auto_name_village','manual'
  match_score    numeric(4,3),
  iou            numeric(4,3),
  decision       text CHECK (decision IN ('PROPOSED','ACCEPTED','REJECTED')),
  decided_by     uuid, decided_at timestamptz,
  PRIMARY KEY (asset_id, source_record_id)
);

CREATE TABLE legal_instrument (                   -- GO, gazette notification, court order
  instrument_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind           text,                            -- 'GO','GAZETTE_PRELIM','GAZETTE_FINAL','COURT_ORDER'
  reference      text,                            -- e.g. 'GO Ms No 168 (2012)' — verify text
  issued_by      text, issued_on date,
  document_uri   text, document_sha256 text
);

CREATE TABLE asset_boundary (
  boundary_id    bigserial PRIMARY KEY,
  asset_id       uuid REFERENCES asset NOT NULL,
  btype          boundary_type NOT NULL,
  lstatus        legal_status NOT NULL DEFAULT 'UNKNOWN',
  geom           geometry(MultiPolygon, 4326) NOT NULL,
  area_m2        double precision GENERATED ALWAYS AS (ST_Area(geom::geography)) STORED,
  source_record_id bigint REFERENCES source_record,      -- null if derived/edited
  derived_from_boundary_id bigint REFERENCES asset_boundary,
  derivation_rule text,                                   -- e.g. 'buffer 30m (>=10ha) per <instrument>'
  instrument_id  uuid REFERENCES legal_instrument,
  positional_accuracy_m numeric,                          -- e.g. georef RMSE
  capture_method text,                                    -- 'source_as_is','georef_pdf','field_survey','analyst_edit'
  edited_reason  text,
  valid_from     timestamptz NOT NULL DEFAULT now(),
  valid_to       timestamptz,
  CHECK (btype <> 'OBSERVED_MAX_EXTENT' OR lstatus = 'NONE')
);
CREATE INDEX ON asset_boundary USING gist (geom);
ALTER TABLE asset ADD CONSTRAINT fk_gov FOREIGN KEY (governing_boundary_id) REFERENCES asset_boundary;

CREATE TABLE admin_unit (
  code text PRIMARY KEY, level text CHECK (level IN ('STATE','DISTRICT','MANDAL','VILLAGE','ULB')),
  name text, parent_code text REFERENCES admin_unit, geom geometry(MultiPolygon,4326),
  source_record_id bigint REFERENCES source_record
);

CREATE TABLE cadastral_parcel (                   -- only if/when Revenue data is provided
  parcel_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  village_code   text, survey_no text, sub_division text,
  land_class     text,                            -- e.g. 'SHIKAM','GOVT','PATTA','ASSIGNED','FOREST' (as recorded)
  record_ref     text,                            -- Bhu Bharati / RoR reference (no owner PII by default)
  geom           geometry(MultiPolygon,4326),
  source_record_id bigint REFERENCES source_record
);
CREATE TABLE asset_parcel_link (asset_id uuid REFERENCES asset, parcel_id uuid REFERENCES cadastral_parcel,
  overlap_m2 double precision, relation text, PRIMARY KEY(asset_id, parcel_id));

-- ---------- Imagery & observations ----------
-- Acquisitions are catalogued in pgSTAC (collections/items); this table mirrors keys we join on.
CREATE TABLE acquisition (
  acquisition_id text PRIMARY KEY,                -- STAC item id
  collection     text,                            -- 'sentinel-2-c1-l2a','sentinel-1-grd','cartosat3-mx',...
  sensor         text, platform text,
  acquired_at    timestamptz NOT NULL,
  gsd_m          numeric,
  processing_baseline text,
  scene_cloud_pct numeric,
  footprint      geometry(MultiPolygon,4326),
  stac_href      text,
  licence        text                             -- governs who may view derived chips
);
CREATE INDEX ON acquisition USING gist (footprint);
CREATE INDEX ON acquisition (acquired_at);

CREATE TABLE pipeline_run (
  run_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind           text,                            -- 'INGEST','OBS','BASELINE','CHANGE','MONTHLY_CLOSE'
  code_version   text NOT NULL,                   -- git sha / container digest
  model_version_id uuid,
  params         jsonb, params_sha256 text,
  started_at timestamptz, finished_at timestamptz, status text
);
CREATE TABLE model_version (
  model_version_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text, task text, artifact_uri text, artifact_sha256 text,
  training_data_snapshot text, metrics jsonb, approved_by uuid, approved_at timestamptz
);

CREATE TABLE observation (                        -- one asset × one acquisition
  asset_id       uuid REFERENCES asset,
  acquisition_id text REFERENCES acquisition,
  acquired_at    timestamptz NOT NULL,            -- copied from acquisition, used for partitioning
  run_id         uuid REFERENCES pipeline_run,
  valid_fraction real,                            -- share of AOI pixels usable
  water_area_m2  double precision,
  water_extent   geometry(MultiPolygon,4326),     -- OBSERVED, never legal
  class_fractions jsonb,                          -- {"W":..,"WV":..,"V":..,"S":..,"F":..,"I":..}
  chip_uri       text, chip_sha256 text,
  PRIMARY KEY (asset_id, acquisition_id, run_id, acquired_at)
) PARTITION BY RANGE (acquired_at);               -- monthly partitions

CREATE TABLE baseline (
  asset_id uuid REFERENCES asset, run_id uuid REFERENCES pipeline_run,
  period_start date, period_end date,
  seasonal_envelope_uri text,                     -- raster COG: water frequency by month
  max_extent geometry(MultiPolygon,4326),
  reference_state_uri text,                       -- frozen state at monitoring start
  PRIMARY KEY (asset_id, run_id)
);

-- ---------- Detection & alerts ----------
CREATE TABLE change_candidate (
  candidate_id   bigserial PRIMARY KEY,
  asset_id       uuid REFERENCES asset,
  run_id         uuid REFERENCES pipeline_run,
  geom           geometry(MultiPolygon,4326),
  area_m2        double precision,
  from_class text, to_class text,
  zone           zone_class,
  zone_areas     jsonb,                           -- m² per zone
  first_seen     date, last_seen date, n_obs_supporting int, n_obs_contradicting int,
  seasonal_test  text,                            -- 'PASS','SEASONAL','INSUFFICIENT_HISTORY'
  confidence     real, severity real,
  tier           text CHECK (tier IN ('A','B')),
  supporting_acquisitions text[]
);
CREATE INDEX ON change_candidate USING gist (geom);

CREATE TABLE alert (
  alert_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_code     text UNIQUE,                     -- 'ALR-2026-11-RRD-00042'
  asset_id       uuid REFERENCES asset NOT NULL,
  governing_boundary_id bigint REFERENCES asset_boundary NOT NULL,   -- frozen reference used
  geom           geometry(MultiPolygon,4326),
  status         alert_status NOT NULL DEFAULT 'NEW',
  severity_label text, confidence real,
  monitoring_month date NOT NULL,
  provisional    boolean DEFAULT false,
  merged_into    uuid REFERENCES alert,
  district_code text, mandal_code text,           -- denormalised for RLS
  assignee_id uuid, due_at timestamptz
);
CREATE TABLE alert_candidate (alert_id uuid REFERENCES alert, candidate_id bigint REFERENCES change_candidate,
  PRIMARY KEY (alert_id, candidate_id));

CREATE TABLE evidence_item (
  evidence_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id uuid REFERENCES alert, inspection_id uuid,
  kind text,                                      -- 'CHIP_BEFORE','CHIP_AFTER','TIMESERIES_PNG','FIELD_PHOTO','HIRES_PAIR','DOSSIER_PDF'
  uri text NOT NULL, sha256 text NOT NULL,
  acquisition_id text REFERENCES acquisition,
  captured_at timestamptz, capture_geom geometry(Point,4326), device_info jsonb
);

CREATE TABLE alert_transition (
  transition_id bigserial PRIMARY KEY,
  alert_id uuid REFERENCES alert, from_status alert_status, to_status alert_status,
  reason_code text, comment text, actor_id uuid NOT NULL, at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE review (
  review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id uuid REFERENCES alert, reviewer_id uuid, stage text,    -- 'DESK','DEPT'
  is_real_change boolean, change_class_corrected text, label_geom geometry(MultiPolygon,4326),
  decision text, comment text, at timestamptz DEFAULT now()
);
CREATE TABLE field_inspection (
  inspection_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id uuid REFERENCES alert, inspector_id uuid,
  visited_at timestamptz, visit_point geometry(Point,4326),
  checklist jsonb, finding text,                  -- 'NO_CHANGE','CHANGE_AUTHORISED','CHANGE_SUSPECTED', ...
  notes text, synced_at timestamptz
);
CREATE TABLE referral (
  referral_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id uuid REFERENCES alert, to_authority text, reference_no text,
  sent_at timestamptz, outcome text, outcome_at timestamptz, document_uri text
);

-- ---------- Users & audit ----------
CREATE TABLE app_user (user_id uuid PRIMARY KEY, idp_subject text UNIQUE, name text, designation text,
  department text, roles text[], active boolean DEFAULT true);
CREATE TABLE user_jurisdiction (user_id uuid REFERENCES app_user, admin_code text REFERENCES admin_unit,
  PRIMARY KEY (user_id, admin_code));

CREATE TABLE audit_event (                        -- append-only, hash-chained
  event_id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor_id uuid, actor_kind text,                 -- 'USER','PIPELINE','SYSTEM'
  entity text, entity_id text, action text,
  before jsonb, after jsonb, client_ip inet, user_agent text,
  prev_hash text, hash text NOT NULL              -- sha256(prev_hash || canonical_json(row))
);
REVOKE UPDATE, DELETE ON audit_event FROM PUBLIC;
```

## 6.4 Linking multiple sources without losing provenance — worked example

Measured data (D2) shows the same physical tank may appear as: a TGRAC L29 polygon (status record), a TGRAC L34 polygon (irrigation tank attributes), a TGIIC BaseLayers L14 polygon, a Survey of India L32 polygon, a Jal Dharohar census point, and (if in HMDA area) an HMDA LakeID with scanned FTL PDF.

```
asset  TG-SNG-AMN-000031  "Pedda Cheruvu (example)"
 ├─ asset_identifier: TGRAC_L29_FID=…, TGRAC_L34_OBJECTID=…, HMDA_LAKE_ID=…, JD_UNIQUE_ID=2/36/…, SURVEY_NO=…
 ├─ asset_source_link: L29 (IoU 1.00 self) ACCEPTED · L34 (IoU 0.83) ACCEPTED auto · BASE14 (IoU 0.61) ACCEPTED manual ·
 │                     SOI32 (IoU 0.12) REJECTED (adjacent kunta) · JD point (within, name match 0.9) ACCEPTED
 ├─ asset_boundary:
 │    #1 MAPPED       lstatus NONE         ← source_record(L29)               accuracy ~? (unknown)
 │    #2 FTL_FINAL    lstatus FINAL        ← georef of HMDA CADASTRAL PDF    instrument: HMDA final notification dd-mm-yyyy, RMSE 4.8 m
 │    #3 BUFFER_DERIVED lstatus NONE       ← derived_from #2, rule '30 m (≥10 ha)' + instrument GO ref (to verify)
 │    #4 OBSERVED_MAX_EXTENT lstatus NONE  ← pipeline_run X, period 2019-2025
 └─ governing_boundary_id = #2  ("final notified FTL takes precedence over mapped outline")
```

Precedence rule (configurable, proposed default): `FTL_FINAL > FTL_PRELIMINARY > CADASTRAL_SHIKAM > MAPPED`. Buffer: `BUFFER_NOTIFIED` if exists else `BUFFER_DERIVED` (clearly labelled as derived in every alert).

## 6.5 Key queries (illustrative)

Zone classification of a candidate:
```sql
WITH g AS (SELECT b.geom FROM asset a JOIN asset_boundary b ON b.boundary_id = a.governing_boundary_id WHERE a.asset_id = $1),
     buf AS (SELECT geom FROM asset_boundary WHERE asset_id=$1 AND btype IN ('BUFFER_NOTIFIED','BUFFER_DERIVED')
             AND valid_to IS NULL ORDER BY btype LIMIT 1)
SELECT
  ST_Area(ST_Intersection(c.geom, g.geom)::geography)                                   AS inside_m2,
  ST_Area(ST_Intersection(c.geom, ST_Difference(buf.geom, g.geom))::geography)          AS buffer_m2,
  ST_Area(ST_Intersection(c.geom, ST_Difference(ST_Buffer(g.geom::geography,100)::geometry, buf.geom))::geography) AS adjacent_m2
FROM change_candidate c, g, buf WHERE c.candidate_id = $2;
```

Assets with no usable observation this month (FR-C9):
```sql
SELECT a.asset_code FROM asset a
WHERE a.monitoring_state='MONITORED' AND NOT EXISTS (
  SELECT 1 FROM observation o JOIN acquisition q USING (acquisition_id)
  WHERE o.asset_id=a.asset_id AND o.valid_fraction >= 0.9
    AND q.acquired_at >= date_trunc('month', $1::date) AND q.acquired_at < date_trunc('month',$1::date) + interval '1 month');
```

## 6.6 Storage layout (object store)
```
s3://llw-evidence/                    (object-lock, governance mode, retention ≥ 10 y)
  raw/sources/{source_id}/{snapshot_id}.gpkg
  ard/{asset_code}/{collection}/{acquisition_id}.tif        (COG, fixed grid)
  derived/{asset_code}/{run_id}/water_{acquisition_id}.tif
  baseline/{asset_code}/{run_id}/envelope.tif
  evidence/{alert_code}/{evidence_id}.{png|jpg|pdf}
  hires/{licence}/{acquisition_id}/...                      (access-controlled by licence)
```
