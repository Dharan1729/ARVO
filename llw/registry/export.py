"""Step 6 — export the registry to ``data/registry/assets_pilot.gpkg`` (CONTRACTS §3).

Layers:
* ``assets``     — one row per current asset (scope pilot: assets with a cell_id), governing geometry,
                   reference_status flattened to ``ref_wbs_2011``, ``ref_wbs_2023``, ``ref_admin``, ``ref_wbcp``,
                   plus identifiers (``;``-joined per scheme) and the number of PROPOSED links awaiting review.
* ``boundaries`` — every boundary row of those assets (current and superseded; ``valid_to`` says which).

The file is rewritten atomically (temp file + rename), so readers never see a half-written GeoPackage.

Run: ``python -m llw.registry.export --scope pilot``
"""
from __future__ import annotations

import argparse
import json
import os

import geopandas as gpd
from sqlalchemy import text

from llw.config import settings
from llw.db import engine, finish_run, start_run

ASSETS_SQL = """
SELECT a.asset_code, a.asset_id::text, a.kind::text, a.primary_name, a.name_te,
       a.district_code, a.district_name, a.mandal_code, a.mandal_name, a.village_code, a.village_name,
       a.cell_id, a.priority, a.monitoring_state, a.governing_boundary_id, a.governing_reason, a.seed_key,
       a.reference_status->>'WBS_2011' AS ref_wbs_2011, a.reference_status->>'WBS_2023' AS ref_wbs_2023,
       a.reference_status->>'Admin' AS ref_admin, a.reference_status->>'WBCP' AS ref_wbcp,
       g.area_m2 AS governing_area_m2,
       (SELECT string_agg(i.scheme || '=' || i.value, '; ' ORDER BY i.scheme, i.value)
          FROM asset_identifier i WHERE i.asset_id = a.asset_id) AS identifiers,
       (SELECT count(*) FROM asset_source_link l WHERE l.asset_id = a.asset_id AND l.decision = 'PROPOSED')
          AS proposed_links,
       g.geom
FROM asset a JOIN asset_boundary g ON g.boundary_id = a.governing_boundary_id
WHERE a.valid_to IS NULL AND {where}
ORDER BY a.asset_code
"""

BOUNDARIES_SQL = """
SELECT b.boundary_id, a.asset_code, b.asset_id::text, b.btype::text, b.lstatus::text, b.area_m2,
       b.source_record_id, s.source_id, r.native_id AS source_native_id,
       b.derived_from_boundary_id, b.derivation_rule, b.instrument_id::text, b.capture_method, b.edited_reason,
       (b.boundary_id = a.governing_boundary_id) AS is_governing,
       b.valid_from::text, b.valid_to::text, b.geom
FROM asset_boundary b JOIN asset a ON a.asset_id = b.asset_id
LEFT JOIN source_record r ON r.source_record_id = b.source_record_id
LEFT JOIN source_snapshot s ON s.snapshot_id = r.snapshot_id
WHERE a.valid_to IS NULL AND {where}
ORDER BY a.asset_code, b.btype, b.boundary_id
"""


def run(scope: str = "pilot") -> dict:
    out = settings().data_dir / "registry" / ("assets_pilot.gpkg" if scope == "pilot" else "assets_state.gpkg")
    run_id = start_run("REGISTRY_EXPORT", {"scope": scope, "path": str(out)})
    try:
        where = "a.cell_id IS NOT NULL" if scope == "pilot" else "TRUE"
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.gpkg")
        if tmp.exists():
            tmp.unlink()
        with engine().connect() as c:
            assets = gpd.read_postgis(text(ASSETS_SQL.format(where=where)), c, geom_col="geom")
            bnd = gpd.read_postgis(text(BOUNDARIES_SQL.format(where=where)), c, geom_col="geom")
        assets.to_file(tmp, layer="assets", driver="GPKG")
        bnd.to_file(tmp, layer="boundaries", driver="GPKG", mode="a")
        os.replace(tmp, out)
        stats = {"path": str(out), "assets": len(assets), "boundaries": len(bnd)}
        finish_run(run_id, "OK", stats)
        return stats
    except Exception as e:
        finish_run(run_id, "FAILED", {"error": repr(e)})
        raise


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=["pilot", "state"], default="pilot")
    print(json.dumps(run(ap.parse_args().scope), indent=1))
