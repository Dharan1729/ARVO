"""Step 5 — typed boundaries per asset.

* **MAPPED** (lstatus NONE, capture_method ``source_as_is``): one row per ACCEPTED polygon
  source link (seed, L34, BaseLayers L14, SOI L32, Satellite-2022 L31, merged duplicates),
  ``source_record_id`` set. Invalid source polygons are repaired with ``make_valid`` (polygonal parts
  kept); such rows carry ``edited_reason`` saying so, and repairs are counted in the run stats.
* **Governing** = the MAPPED row of the asset's seed record (L29 outline, or the L34/L14 outline that
  created the asset). Reason: "mapped outline — no notified FTL available".
* **BUFFER_DERIVED** (lstatus NONE): governing geometry buffered outward by 30 m when the governing
  area is ≥ 10 ha, else 9 m — the lake-buffer rule attributed to GO Ms No 168 (2012) by secondary
  sources (text **not yet verified**). Computed in EPSG:32644 and stored as the full polygon
  (waterbody + ring), linked to a ``legal_instrument`` row for that GO.
* ``area_m2`` = ``ST_Area(geom::geography)``.

Versioning, never overwrite: if a source geometry changes, the current row gets ``valid_to = now()`` and
a new row is inserted; buffers derived from a superseded governing row are superseded likewise.
Idempotent: unchanged inputs produce no writes.

Run: ``python -m llw.registry.boundaries``
"""
from __future__ import annotations

import json
import time

import shapely
from sqlalchemy import text

from llw.db import finish_run, start_run, tx
from llw.registry import common as C

BUFFER_AREA_THRESHOLD_M2 = 100_000.0     # 10 ha
BUFFER_LARGE_M, BUFFER_SMALL_M = 30.0, 9.0
GO_REFERENCE = "GO Ms No 168 (2012)"
GO_NOTE = ("lake buffer rule as reported by secondary sources: 30 m for waterbodies ≥ 10 ha, 9 m for < 10 ha; "
           "GO text not obtained — to be verified against GO text")
# same text for SQL format(): %s = distance, area, comparator
DERIVATION_RULE_SQL = ("BUFFER_DERIVED: governing boundary buffered outward by %s m (governing area %s m² "
                       "%s 10 ha) in EPSG:32644; polygon includes the waterbody. Rule per GO Ms No 168 of 2012 as "
                       "reported by secondary sources — to be verified against GO text. No legal force.")
POLYGON_SOURCES = (C.L29, C.L34, C.B14, C.SOI, C.L31)


def buffer_distance_m(area_m2: float) -> float:
    """Buffer width for a waterbody of ``area_m2``: 30 m if ≥ 10 ha else 9 m."""
    if area_m2 is None or area_m2 < 0:
        raise ValueError("area must be a non-negative number")
    return BUFFER_LARGE_M if area_m2 >= BUFFER_AREA_THRESHOLD_M2 else BUFFER_SMALL_M


def ensure_instrument(c) -> str:
    ref = f"{GO_REFERENCE} — {GO_NOTE}"
    iid = c.execute(text("SELECT instrument_id FROM legal_instrument WHERE kind='GO' AND reference LIKE :r || '%' "
                         "ORDER BY instrument_id LIMIT 1"), {"r": GO_REFERENCE}).scalar()
    if iid is None:
        iid = c.execute(text("INSERT INTO legal_instrument(kind, reference, issued_by) VALUES "
                             "('GO', :ref, :by) RETURNING instrument_id"),
                        {"ref": ref, "by": "Govt of (undivided) Andhra Pradesh, MA&UD Dept — as reported; to be verified"}).scalar()
    return str(iid)


def run() -> dict:
    run_id = start_run("REGISTRY_BOUNDARIES", {"buffer": {"threshold_m2": BUFFER_AREA_THRESHOLD_M2,
                                                         "large_m": BUFFER_LARGE_M, "small_m": BUFFER_SMALL_M}})
    t0 = time.time()
    st: dict = {}
    try:
        with tx(actor=C.ACTOR) as c:
            iid = ensure_instrument(c)
            rows = c.execute(text(
                "SELECT l.asset_id, l.source_record_id, (l.match_method = 'seed') AS is_seed, s.source_id, "
                "       ST_AsBinary(r.geom) AS wkb "
                "FROM asset_source_link l JOIN source_record r USING (source_record_id) "
                "JOIN source_snapshot s USING (snapshot_id) JOIN asset a ON a.asset_id = l.asset_id "
                "WHERE l.decision='ACCEPTED' AND s.source_id = ANY(:src) AND r.geom IS NOT NULL "
                "AND a.valid_to IS NULL ORDER BY l.asset_id, l.source_record_id"),
                {"src": list(POLYGON_SOURCES)}).all()
            geoms = shapely.from_wkb([bytes(r.wkb) for r in rows])
            fixed, n_rep, n_empty = C.polygonal_make_valid(geoms)
            repaired = ~shapely.is_valid(geoms)
            st["mapped_candidates"] = len(rows)
            st["make_valid_repairs"], st["emptied_after_repair"] = n_rep, n_empty

            c.execute(text("CREATE TEMP TABLE _mb (asset_id uuid, source_record_id bigint, is_seed boolean, "
                           "repaired boolean, geom geometry(MultiPolygon,4326)) ON COMMIT DROP"))
            cur = c.connection.driver_connection.cursor()
            with cur.copy("COPY _mb (asset_id, source_record_id, is_seed, repaired, geom) FROM STDIN") as cp:
                for r, g, rep in zip(rows, fixed, repaired):
                    if g is None:
                        continue
                    cp.write_row((r.asset_id, r.source_record_id, r.is_seed, bool(rep),
                                  shapely.to_wkb(shapely.set_srid(g, 4326), hex=True, include_srid=True)))

            # supersede MAPPED rows whose geometry changed or whose link is no longer ACCEPTED
            st["mapped_superseded"] = c.execute(text(
                "UPDATE asset_boundary b SET valid_to = now() WHERE b.btype='MAPPED' AND b.valid_to IS NULL "
                "AND b.source_record_id IS NOT NULL AND b.asset_id IN (SELECT asset_id FROM _mb) AND NOT EXISTS ("
                "  SELECT 1 FROM _mb m WHERE m.asset_id=b.asset_id AND m.source_record_id=b.source_record_id "
                "  AND ST_AsEWKB(m.geom) = ST_AsEWKB(b.geom))")).rowcount
            st["mapped_inserted"] = c.execute(text(
                "INSERT INTO asset_boundary (asset_id, btype, lstatus, geom, area_m2, source_record_id, capture_method, "
                "  edited_reason) "
                "SELECT m.asset_id, 'MAPPED', 'NONE', m.geom, ST_Area(m.geom::geography), m.source_record_id, "
                "  'source_as_is', CASE WHEN m.repaired THEN 'invalid source geometry repaired with make_valid "
                "(polygonal parts kept); no other change' END "
                "FROM _mb m WHERE NOT EXISTS (SELECT 1 FROM asset_boundary b WHERE b.asset_id=m.asset_id "
                "  AND b.btype='MAPPED' AND b.source_record_id=m.source_record_id AND b.valid_to IS NULL)")).rowcount

            # governing = current MAPPED row of the seed record
            st["governing_set"] = c.execute(text(
                "UPDATE asset a SET governing_boundary_id = b.boundary_id, "
                "  governing_reason = coalesce(a.governing_reason, :why) "
                "FROM _mb m JOIN asset_boundary b ON b.asset_id=m.asset_id AND b.btype='MAPPED' "
                "  AND b.source_record_id=m.source_record_id AND b.valid_to IS NULL "
                "WHERE m.is_seed AND a.asset_id=m.asset_id AND a.governing_boundary_id IS DISTINCT FROM b.boundary_id"),
                {"why": "mapped outline — no notified FTL available"}).rowcount

            # BUFFER_DERIVED from the governing row
            st["buffers_superseded"] = c.execute(text(
                "UPDATE asset_boundary b SET valid_to = now() FROM asset a WHERE b.asset_id=a.asset_id "
                "AND b.btype='BUFFER_DERIVED' AND b.valid_to IS NULL "
                "AND b.derived_from_boundary_id IS DISTINCT FROM a.governing_boundary_id")).rowcount
            res = c.execute(text(
                "INSERT INTO asset_boundary (asset_id, btype, lstatus, geom, area_m2, derived_from_boundary_id, "
                "  derivation_rule, instrument_id, capture_method) "
                "SELECT q.asset_id, 'BUFFER_DERIVED', 'NONE', x.g, ST_Area(x.g::geography), q.boundary_id, "
                "  format(:tmpl, q.d, round(q.area_m2::numeric), CASE WHEN q.d = :big THEN '≥' ELSE '<' END), "
                "  CAST(:iid AS uuid), 'derived_rule' "
                "FROM (SELECT a.asset_id, g.boundary_id, g.area_m2, g.geom, "
                "        CASE WHEN g.area_m2 >= :th THEN CAST(:big AS float8) ELSE CAST(:small AS float8) END AS d "
                "      FROM asset a JOIN asset_boundary g ON g.boundary_id = a.governing_boundary_id "
                "      WHERE a.valid_to IS NULL AND NOT EXISTS (SELECT 1 FROM asset_boundary b WHERE b.asset_id=a.asset_id "
                "        AND b.btype='BUFFER_DERIVED' AND b.valid_to IS NULL AND b.derived_from_boundary_id=g.boundary_id)) q "
                "CROSS JOIN LATERAL (SELECT ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_Transform(ST_Buffer("
                "  ST_Transform(q.geom, 32644), q.d), 4326)), 3)) AS g) x RETURNING (derivation_rule LIKE '%by 30 m%') AS large"),
                {"tmpl": DERIVATION_RULE_SQL, "th": BUFFER_AREA_THRESHOLD_M2, "big": BUFFER_LARGE_M,
                 "small": BUFFER_SMALL_M, "iid": iid})
            flags = [r.large for r in res]
            st["buffers_inserted"], st["buffers_inserted_30m"] = len(flags), sum(flags)

            st["current_by_type"] = dict(c.execute(text(
                "SELECT btype::text, count(*) FROM asset_boundary WHERE valid_to IS NULL GROUP BY 1")).all())
            st["invalid_current_boundaries"] = c.execute(text(
                "SELECT count(*) FROM asset_boundary WHERE valid_to IS NULL AND NOT ST_IsValid(geom)")).scalar()
            st["monitored_without_governing"] = c.execute(text(
                "SELECT count(*) FROM asset WHERE monitoring_state='MONITORED' AND governing_boundary_id IS NULL")).scalar()
        st["seconds"] = round(time.time() - t0, 1)
        finish_run(run_id, "OK", st)
        return st
    except Exception as e:
        finish_run(run_id, "FAILED", {"error": repr(e), **st})
        raise


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
