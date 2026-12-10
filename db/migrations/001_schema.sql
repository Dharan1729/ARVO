-- Lake & Land Watch — core schema (v1). Mirrors docs/06-data-model.md.
-- Applied automatically by the PostGIS container on first start; idempotent guards used where practical.

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ===================== Enumerations =====================
DO $$ BEGIN
  CREATE TYPE asset_kind AS ENUM ('LAKE','TANK','KUNTA','POND','RESERVOIR','CHECK_DAM','NALA','GOVT_LAND','OTHER');
  CREATE TYPE boundary_type AS ENUM ('MAPPED','FTL_PRELIMINARY','FTL_FINAL','BUFFER_NOTIFIED','BUFFER_DERIVED',
                                     'CADASTRAL_SHIKAM','GOVT_PARCEL','OBSERVED_MAX_EXTENT');
  CREATE TYPE legal_status AS ENUM ('NONE','PRELIMINARY','FINAL','DISPUTED','SUPERSEDED','UNKNOWN');
  CREATE TYPE alert_status AS ENUM ('NEW','TRIAGED','NEEDS_HIRES','ASSIGNED_FIELD','FIELD_VERIFIED','NO_ENCROACHMENT',
                                    'AUTHORISED_WORK','SUSPECTED_ENCROACHMENT','REFERRED','ACTION_RECORDED',
                                    'DISMISSED','MERGED','CLOSED','REOPENED');
  CREATE TYPE zone_class AS ENUM ('INSIDE_GOVERNING','INSIDE_BUFFER','ADJACENT_OUTER','OUTSIDE','BOUNDARY_UNCERTAIN');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- ===================== Sources & provenance =====================
CREATE TABLE IF NOT EXISTS data_source (
  source_id        text PRIMARY KEY,
  publisher        text NOT NULL,
  endpoint_url     text,
  licence_note     text,
  authority_level  text CHECK (authority_level IN ('LEGAL','OFFICIAL_REFERENCE','DERIVED','THIRD_PARTY')),
  notes            text
);

CREATE TABLE IF NOT EXISTS source_snapshot (
  snapshot_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id     text NOT NULL REFERENCES data_source,
  retrieved_at  timestamptz NOT NULL,
  method        text,
  raw_uri       text,
  raw_sha256    text,
  record_count  int,
  server_count  int
);

CREATE TABLE IF NOT EXISTS source_record (
  source_record_id bigserial PRIMARY KEY,
  snapshot_id      uuid NOT NULL REFERENCES source_snapshot,
  native_id        text NOT NULL,
  attributes       jsonb NOT NULL,
  geom             geometry(Geometry, 4326),
  geom_valid       boolean,
  content_sha256   text NOT NULL,
  UNIQUE (snapshot_id, native_id)
);
CREATE INDEX IF NOT EXISTS source_record_geom_gix ON source_record USING gist (geom);

-- ===================== Administrative units =====================
CREATE TABLE IF NOT EXISTS admin_unit (
  code         text PRIMARY KEY,
  level        text NOT NULL CHECK (level IN ('STATE','DISTRICT','MANDAL','VILLAGE','ULB')),
  name         text,
  parent_code  text,
  geom         geometry(MultiPolygon, 4326),
  source_record_id bigint REFERENCES source_record
);
CREATE INDEX IF NOT EXISTS admin_unit_geom_gix ON admin_unit USING gist (geom);

-- ===================== Processing cells =====================
CREATE TABLE IF NOT EXISTS processing_cell (
  cell_id    text PRIMARY KEY,
  name       text,
  stratum    text,
  crs        text NOT NULL,
  res_m      real NOT NULL,
  transform  double precision[] NOT NULL,      -- affine a,b,c,d,e,f
  width      int NOT NULL,
  height     int NOT NULL,
  geom       geometry(Polygon, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS processing_cell_geom_gix ON processing_cell USING gist (geom);

-- ===================== Canonical assets =====================
CREATE TABLE IF NOT EXISTS asset (
  asset_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  asset_code       text UNIQUE NOT NULL,
  kind             asset_kind NOT NULL,
  primary_name     text,
  name_te          text,
  district_code    text, mandal_code text, village_code text, ulb_code text,
  district_name    text, mandal_name text, village_name text,
  cell_id          text REFERENCES processing_cell,
  governing_boundary_id bigint,
  governing_reason text,
  monitoring_state text NOT NULL DEFAULT 'DRAFT' CHECK (monitoring_state IN ('DRAFT','MONITORED','PAUSED','RETIRED')),
  priority         smallint NOT NULL DEFAULT 3,
  reference_status jsonb,                         -- e.g. {"WBS_2011": "...", "WBS_2023": "..."} from TGRAC (not ground truth)
  valid_from       timestamptz NOT NULL DEFAULT now(),
  valid_to         timestamptz,
  superseded_by    uuid REFERENCES asset
);
CREATE INDEX IF NOT EXISTS asset_cell_idx ON asset (cell_id);

CREATE TABLE IF NOT EXISTS asset_identifier (
  asset_id         uuid NOT NULL REFERENCES asset,
  scheme           text NOT NULL,
  value            text NOT NULL,
  source_record_id bigint REFERENCES source_record,
  PRIMARY KEY (asset_id, scheme, value)
);

CREATE TABLE IF NOT EXISTS asset_source_link (
  asset_id         uuid NOT NULL REFERENCES asset,
  source_record_id bigint NOT NULL REFERENCES source_record,
  match_method     text,
  match_score      numeric(4,3),
  iou              numeric(4,3),
  decision         text NOT NULL CHECK (decision IN ('PROPOSED','ACCEPTED','REJECTED')),
  decided_by       text,
  decided_at       timestamptz,
  PRIMARY KEY (asset_id, source_record_id)
);

CREATE TABLE IF NOT EXISTS legal_instrument (
  instrument_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind            text,
  reference       text,
  issued_by       text,
  issued_on       date,
  document_uri    text,
  document_sha256 text
);

CREATE TABLE IF NOT EXISTS asset_boundary (
  boundary_id              bigserial PRIMARY KEY,
  asset_id                 uuid NOT NULL REFERENCES asset,
  btype                    boundary_type NOT NULL,
  lstatus                  legal_status NOT NULL DEFAULT 'UNKNOWN',
  geom                     geometry(MultiPolygon, 4326) NOT NULL,
  area_m2                  double precision,
  source_record_id         bigint REFERENCES source_record,
  derived_from_boundary_id bigint REFERENCES asset_boundary,
  derivation_rule          text,
  instrument_id            uuid REFERENCES legal_instrument,
  positional_accuracy_m    numeric,
  capture_method           text,
  edited_reason            text,
  valid_from               timestamptz NOT NULL DEFAULT now(),
  valid_to                 timestamptz,
  CHECK (btype <> 'OBSERVED_MAX_EXTENT' OR lstatus = 'NONE')
);
CREATE INDEX IF NOT EXISTS asset_boundary_geom_gix ON asset_boundary USING gist (geom);
CREATE INDEX IF NOT EXISTS asset_boundary_asset_idx ON asset_boundary (asset_id, btype);
DO $$ BEGIN
  ALTER TABLE asset ADD CONSTRAINT fk_asset_governing FOREIGN KEY (governing_boundary_id) REFERENCES asset_boundary;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS cadastral_parcel (
  parcel_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  village_code     text, survey_no text, sub_division text,
  land_class       text,
  record_ref       text,
  geom             geometry(MultiPolygon, 4326),
  source_record_id bigint REFERENCES source_record
);
CREATE TABLE IF NOT EXISTS asset_parcel_link (
  asset_id uuid REFERENCES asset, parcel_id uuid REFERENCES cadastral_parcel,
  overlap_m2 double precision, relation text, PRIMARY KEY (asset_id, parcel_id)
);

-- ===================== Pipeline provenance =====================
CREATE TABLE IF NOT EXISTS model_version (
  model_version_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name                   text NOT NULL,
  task                   text NOT NULL,              -- 'landstate_seg', 'bitemporal_cd', ...
  architecture           text,
  classes                jsonb,
  artifact_uri           text,
  artifact_sha256        text,
  training_data_snapshot text,
  config                 jsonb,
  metrics                jsonb,
  approved_by            text,
  approved_at            timestamptz,
  created_at             timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pipeline_run (
  run_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind             text NOT NULL,              -- 'REGISTRY','INGEST_S2','INGEST_S1','INFER','BASELINE','CHANGE','MONTHLY_CLOSE'
  code_version     text NOT NULL,
  model_version_id uuid REFERENCES model_version,
  params           jsonb,
  params_sha256    text,
  started_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  status           text NOT NULL DEFAULT 'RUNNING',
  stats            jsonb
);

-- ===================== Imagery =====================
CREATE TABLE IF NOT EXISTS acquisition (
  acquisition_id      text PRIMARY KEY,           -- STAC item id
  collection          text NOT NULL,
  sensor              text,
  platform            text,
  acquired_at         timestamptz NOT NULL,
  gsd_m               numeric,
  processing_baseline text,
  scene_cloud_pct     numeric,
  footprint           geometry(MultiPolygon, 4326),
  stac_href           text,
  licence             text
);
CREATE INDEX IF NOT EXISTS acquisition_fp_gix ON acquisition USING gist (footprint);
CREATE INDEX IF NOT EXISTS acquisition_time_idx ON acquisition (acquired_at);

-- One analysis-ready raster per (cell, sensor, date) on the fixed grid
CREATE TABLE IF NOT EXISTS cell_observation (
  cell_id        text NOT NULL REFERENCES processing_cell,
  obs_date       date NOT NULL,
  collection     text NOT NULL,
  acquisition_ids text[] NOT NULL,              -- may mosaic >1 granule for the same date
  ard_uri        text NOT NULL,                 -- COG path
  ard_sha256     text,
  bands          text[] NOT NULL,
  valid_fraction real NOT NULL,
  run_id         uuid REFERENCES pipeline_run,
  PRIMARY KEY (cell_id, obs_date, collection)
);

-- Model / index products per cell observation (e.g. land-state class map, water probability)
CREATE TABLE IF NOT EXISTS cell_product (
  cell_id          text NOT NULL,
  obs_date         date NOT NULL,
  collection       text NOT NULL,
  product          text NOT NULL,               -- 'landstate','water_prob','indices'
  uri              text NOT NULL,
  model_version_id uuid REFERENCES model_version,
  run_id           uuid REFERENCES pipeline_run,
  PRIMARY KEY (cell_id, obs_date, collection, product),
  FOREIGN KEY (cell_id, obs_date, collection) REFERENCES cell_observation
);

-- Per-asset statistics for each observation (observed, never legal)
CREATE TABLE IF NOT EXISTS observation (
  asset_id        uuid NOT NULL REFERENCES asset,
  obs_date        date NOT NULL,
  collection      text NOT NULL,
  run_id          uuid REFERENCES pipeline_run,
  valid_fraction  real NOT NULL,
  water_area_m2   double precision,
  class_fractions jsonb,                         -- {"W":..,"WV":..,"V":..,"S":..,"F":..,"I":..} within governing geometry
  indices         jsonb,                         -- mean MNDWI/NDVI/NDBI etc. within governing geometry
  water_extent    geometry(MultiPolygon, 4326),
  PRIMARY KEY (asset_id, obs_date, collection)
);
CREATE INDEX IF NOT EXISTS observation_date_idx ON observation (obs_date);

CREATE TABLE IF NOT EXISTS baseline (
  asset_id              uuid NOT NULL REFERENCES asset,
  run_id                uuid NOT NULL REFERENCES pipeline_run,
  period_start          date,
  period_end            date,
  seasonal_envelope_uri text,
  reference_state_uri   text,
  max_extent            geometry(MultiPolygon, 4326),
  stats                 jsonb,
  PRIMARY KEY (asset_id, run_id)
);

-- ===================== Detection & alerts =====================
CREATE TABLE IF NOT EXISTS change_candidate (
  candidate_id           bigserial PRIMARY KEY,
  asset_id               uuid NOT NULL REFERENCES asset,
  run_id                 uuid REFERENCES pipeline_run,
  geom                   geometry(MultiPolygon, 4326) NOT NULL,
  area_m2                double precision,
  from_class             text,
  to_class               text,
  zone                   zone_class,
  zone_areas             jsonb,
  first_seen             date,
  last_seen              date,
  n_obs_supporting       int,
  n_obs_contradicting    int,
  seasonal_test          text,
  confidence             real,
  severity               real,
  tier                   text CHECK (tier IN ('A','B')),
  state                  text,                    -- 'NEW','PERSISTENT','TRANSIENT','ALERTED'
  supporting_obs         date[]
);
CREATE INDEX IF NOT EXISTS change_candidate_geom_gix ON change_candidate USING gist (geom);

CREATE TABLE IF NOT EXISTS alert (
  alert_id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_code            text UNIQUE NOT NULL,
  asset_id              uuid NOT NULL REFERENCES asset,
  governing_boundary_id bigint NOT NULL REFERENCES asset_boundary,
  geom                  geometry(MultiPolygon, 4326) NOT NULL,
  area_m2               double precision,
  change_type           text,
  zone                  zone_class,
  status                alert_status NOT NULL DEFAULT 'NEW',
  severity_label        text,
  severity              real,
  confidence            real,
  monitoring_month      date NOT NULL,
  first_seen            date,
  provisional           boolean NOT NULL DEFAULT false,
  summary               text,
  merged_into           uuid REFERENCES alert,
  district_code         text,
  mandal_code           text,
  assignee              text,
  due_at                timestamptz,
  run_id                uuid REFERENCES pipeline_run,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS alert_geom_gix ON alert USING gist (geom);
CREATE INDEX IF NOT EXISTS alert_status_idx ON alert (status, monitoring_month);

CREATE TABLE IF NOT EXISTS alert_candidate (
  alert_id uuid REFERENCES alert, candidate_id bigint REFERENCES change_candidate,
  PRIMARY KEY (alert_id, candidate_id)
);

CREATE TABLE IF NOT EXISTS evidence_item (
  evidence_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id       uuid REFERENCES alert,
  inspection_id  uuid,
  kind           text NOT NULL,      -- 'CHIP_BEFORE','CHIP_AFTER','CLASS_BEFORE','CLASS_AFTER','TIMESERIES','FIELD_PHOTO','DOSSIER_PDF'
  uri            text NOT NULL,
  sha256         text NOT NULL,
  obs_date       date,
  collection     text,
  captured_at    timestamptz,
  capture_geom   geometry(Point, 4326),
  meta           jsonb
);

CREATE TABLE IF NOT EXISTS alert_transition (
  transition_id bigserial PRIMARY KEY,
  alert_id      uuid NOT NULL REFERENCES alert,
  from_status   alert_status,
  to_status     alert_status NOT NULL,
  reason_code   text,
  comment       text,
  actor         text NOT NULL,
  at            timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS review (
  review_id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id               uuid NOT NULL REFERENCES alert,
  reviewer               text NOT NULL,
  stage                  text,
  is_real_change         boolean,
  change_class_corrected text,
  label_geom             geometry(MultiPolygon, 4326),
  decision               text,
  comment                text,
  at                     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS field_inspection (
  inspection_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id      uuid NOT NULL REFERENCES alert,
  inspector     text,
  visited_at    timestamptz,
  visit_point   geometry(Point, 4326),
  checklist     jsonb,
  finding       text,
  notes         text,
  synced_at     timestamptz
);

CREATE TABLE IF NOT EXISTS referral (
  referral_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  alert_id     uuid NOT NULL REFERENCES alert,
  to_authority text, reference_no text, sent_at timestamptz,
  outcome text, outcome_at timestamptz, document_uri text
);

-- ===================== Users & audit =====================
CREATE TABLE IF NOT EXISTS app_user (
  user_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username    text UNIQUE NOT NULL,
  name        text,
  designation text,
  department  text,
  roles       text[] NOT NULL DEFAULT '{}',
  password_hash text,
  active      boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS user_jurisdiction (
  user_id    uuid REFERENCES app_user,
  admin_code text,
  PRIMARY KEY (user_id, admin_code)
);

CREATE TABLE IF NOT EXISTS audit_event (
  event_id    bigserial PRIMARY KEY,
  at          timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor       text,
  actor_kind  text,                 -- 'USER','PIPELINE','SYSTEM'
  entity      text,
  entity_id   text,
  action      text,
  before      jsonb,
  after       jsonb,
  client_ip   inet,
  user_agent  text,
  prev_hash   text,
  hash        text NOT NULL
);

-- Hash-chain trigger: each audit row commits to the previous one (tamper evidence).
CREATE OR REPLACE FUNCTION audit_event_chain() RETURNS trigger AS $$
DECLARE p text;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('audit_event_chain'));
  SELECT hash INTO p FROM audit_event ORDER BY event_id DESC LIMIT 1;
  NEW.prev_hash := coalesce(p, 'GENESIS');
  NEW.hash := encode(digest(NEW.prev_hash || coalesce(NEW.actor,'') || coalesce(NEW.entity,'') ||
                            coalesce(NEW.entity_id,'') || coalesce(NEW.action,'') ||
                            coalesce(NEW.before::text,'') || coalesce(NEW.after::text,'') || NEW.at::text, 'sha256'), 'hex');
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_chain ON audit_event;
CREATE TRIGGER trg_audit_chain BEFORE INSERT ON audit_event FOR EACH ROW EXECUTE FUNCTION audit_event_chain();

CREATE OR REPLACE FUNCTION audit_event_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_event is append-only'; END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_immutable ON audit_event;
CREATE TRIGGER trg_audit_immutable BEFORE UPDATE OR DELETE ON audit_event FOR EACH ROW EXECUTE FUNCTION audit_event_immutable();

-- Alert status changes are audited automatically.
CREATE OR REPLACE FUNCTION alert_audit() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, after)
    VALUES (coalesce(current_setting('llw.actor', true), 'pipeline'), 'PIPELINE', 'alert', NEW.alert_id::text, 'CREATE',
            jsonb_build_object('status', NEW.status, 'alert_code', NEW.alert_code));
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, before, after)
    VALUES (coalesce(current_setting('llw.actor', true), 'unknown'), 'USER', 'alert', NEW.alert_id::text, 'STATUS',
            jsonb_build_object('status', OLD.status), jsonb_build_object('status', NEW.status));
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_alert_audit ON alert;
CREATE TRIGGER trg_alert_audit AFTER INSERT OR UPDATE ON alert FOR EACH ROW EXECUTE FUNCTION alert_audit();
