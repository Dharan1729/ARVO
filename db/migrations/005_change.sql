-- 005_change.sql — change-engine additions (owner: change component). Idempotent.
-- Apply: docker compose exec -T db psql -U llw -d llw -f /docker-entrypoint-initdb.d/005_change.sql

-- ---------- change_candidate: one row per tracked change (updated month by month, FR-C8)
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS engine_key        text;     -- '{mode}-{config sha8}'
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS track_key         text;     -- '{asset_code}-{first_seen}-{seq}'
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS cell_id           text;
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS change_type       text;     -- FILL | BUILT | AGRI_INGRESS | WATER_LOSS
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS confirmed         boolean NOT NULL DEFAULT false;  -- survived a wet season
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS contradicting_obs date[];
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS trajectory_support real;    -- share of pixels with a harmonic-model break
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS monitoring_month  date;     -- last month that updated this row
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS closed_month      date;     -- month it became TRANSIENT
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS history           jsonb;    -- monthly snapshots {month,state,area_m2,...}
ALTER TABLE change_candidate ADD COLUMN IF NOT EXISTS updated_at        timestamptz NOT NULL DEFAULT now();
CREATE UNIQUE INDEX IF NOT EXISTS change_candidate_track_uq ON change_candidate (engine_key, track_key);
CREATE INDEX IF NOT EXISTS change_candidate_asset_idx ON change_candidate (asset_id, state);
CREATE INDEX IF NOT EXISTS change_candidate_cell_idx ON change_candidate (cell_id, engine_key);

-- ---------- alert: provenance of the engine configuration and the tracked change it came from
ALTER TABLE alert ADD COLUMN IF NOT EXISTS engine_key text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS track_key  text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS cell_id    text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS confirmed  boolean NOT NULL DEFAULT false;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS n_obs_supporting int;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS last_seen  date;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS from_class text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS to_class   text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS zone_areas jsonb;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS candidate_state text;
ALTER TABLE alert ADD COLUMN IF NOT EXISTS asset_coverage real;    -- share of governing area inside the processed cell grid (<1 = partial)   -- mirror of the tracked candidate (e.g. TRANSIENT = reverted)
CREATE INDEX IF NOT EXISTS alert_cell_month_idx ON alert (cell_id, monitoring_month);

-- ---------- explicit per-asset per-month observation status (FR-C9, AC-4)
CREATE TABLE IF NOT EXISTS asset_month_status (
  asset_id         uuid NOT NULL REFERENCES asset,
  month            date NOT NULL,                       -- first day of month
  s2_usable_obs    int  NOT NULL DEFAULT 0,             -- S2 dates with governing valid fraction >= settings.min_valid_fraction
  s2_partial_obs   int  NOT NULL DEFAULT 0,             -- S2 dates with 0.25 <= valid fraction < min_valid_fraction
  s1_obs           int  NOT NULL DEFAULT 0,             -- S1 dates covering >= 50 % of the governing geometry
  status           text NOT NULL CHECK (status IN ('OBSERVED','PARTIAL','S1_ONLY','NO_OBSERVATION')),
  seasonal_dry_m2  double precision,                    -- max-extent area dry this month but expected dry (FR-C5 log)
  seasonal_basin_dry boolean,                           -- basin-wide drying: water-loss/agri suppressed as SEASONAL
  refilled         boolean,                             -- >= 50 % of expected-wet area observed wet
  n_open_candidates int,
  engine_key       text,
  run_id           uuid REFERENCES pipeline_run,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (asset_id, month)
);
ALTER TABLE asset_month_status ADD COLUMN IF NOT EXISTS asset_coverage real;  -- status refers to the in-grid part only
CREATE INDEX IF NOT EXISTS asset_month_status_month_idx ON asset_month_status (month, status);

-- ---------- baseline: which engine configuration produced it
ALTER TABLE baseline ADD COLUMN IF NOT EXISTS engine_key text;
