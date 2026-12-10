-- Lake & Land Watch — registry support (v2). Idempotent; safe to re-run.
-- Owner: registry component (llw/registry). See llw/registry/README.md and docs/dev/CONTRACTS.md §5–6.

-- 1. Stable asset identity across re-runs and new source snapshots.
--    seed_key = '<source_id>:<native_id>' of the source record that created the asset
--    (e.g. 'TGRAC_TIS_L29:1234'). Asset codes are re-used for the same seed on every run.
ALTER TABLE asset ADD COLUMN IF NOT EXISTS seed_key text;
CREATE UNIQUE INDEX IF NOT EXISTS asset_seed_key_uq ON asset (seed_key) WHERE seed_key IS NOT NULL;

-- 2. Score components of every reconciliation decision, so a human reviewer can see *why*
--    (iou, containment, name/village similarity, distance, conflict notes).
ALTER TABLE asset_source_link ADD COLUMN IF NOT EXISTS match_detail jsonb;
CREATE INDEX IF NOT EXISTS asset_source_link_record_idx ON asset_source_link (source_record_id);

-- 3. A raw file is loaded once per source (skip-if-loaded keyed on its sha256).
CREATE UNIQUE INDEX IF NOT EXISTS source_snapshot_sha_uq ON source_snapshot (source_id, raw_sha256);

-- 4. Lookup helpers.
CREATE INDEX IF NOT EXISTS asset_identifier_scheme_value_idx ON asset_identifier (scheme, value);
CREATE INDEX IF NOT EXISTS admin_unit_level_idx ON admin_unit (level);

-- 5. No duplicate *current* boundaries: one current row per (asset, type, source record) and per
--    (asset, type, parent boundary) for derived types. Superseded rows keep valid_to set.
CREATE UNIQUE INDEX IF NOT EXISTS asset_boundary_current_src_uq
  ON asset_boundary (asset_id, btype, source_record_id)
  WHERE valid_to IS NULL AND source_record_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS asset_boundary_current_derived_uq
  ON asset_boundary (asset_id, btype, derived_from_boundary_id)
  WHERE valid_to IS NULL AND derived_from_boundary_id IS NOT NULL;
