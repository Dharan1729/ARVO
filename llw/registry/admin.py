"""Step 3 — populate ``admin_unit`` (STATE, DISTRICT, MANDAL, VILLAGE) from TGRAC TIS layers.

Codes (no official LGD codes are present in the sources, so none are invented):

* STATE    ``TG`` — union of the district polygons.
* DISTRICT ``D-<SLUG(DISTRICT_NAME)>`` from TIS L5 (33 districts), e.g. ``D-RANGAREDDY``.
* VILLAGE  ``vlgcd11`` (Census-2011 village code) from TIS L10 when it identifies one village:
    - unique, non-blank code → the code itself;
    - code shared by several rows with the same (village, mandal, district) names → rows dissolved
      into one unit with that code;
    - code shared by *different* villages → ``<vlgcd11>/<OBJECTID>`` for each;
    - blank code (230 rows, mostly 'Forest') → ``TISV-<OBJECTID>``.
* MANDAL   ``M-<district slug>-<SLUG(MANDAL_NAME)>``. TIS L8 *Mandal Boundary* is served without
  geometry, so mandal polygons are **derived** by dissolving L10 villages by (district, MANDAL_NAME).
  They carry no ``source_record_id`` (derived, not a source feature).

The village layer spells some district names differently from L5 (``Medchal_Malkajgiri`` vs
``Medchal Malkajgiri``, ``Hanamkonda`` vs ``Hanumakonda``); each village district name is mapped to
the L5 district that contains the majority of its villages' representative points (agreement logged).

Invalid source polygons are repaired with ``make_valid`` (polygonal parts kept) and counted.

Run: ``python -m llw.registry.admin``
"""
from __future__ import annotations

import json
import re
from collections import Counter

import geopandas as gpd
import numpy as np
import shapely
from sqlalchemy import text

from llw.db import finish_run, start_run, tx
from llw.registry import common as C


def slug(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "-", (s or "").upper()).strip("-") or "UNKNOWN"


def build_units() -> tuple[list[dict], dict]:
    stats: dict = {}
    with tx() as c:
        dis = C.read_records(c, C.DIS)
        vil = C.read_records(c, C.VIL)
    stats["district_records"], stats["village_records"] = len(dis), len(vil)

    dis_geoms, rep_d, _ = C.polygonal_make_valid(dis.geometry.values)
    vil_geoms, rep_v, emp_v = C.polygonal_make_valid(vil.geometry.values)
    stats["make_valid_repairs"] = {"district": rep_d, "village": rep_v, "village_emptied": emp_v}

    units: list[dict] = []
    # ---- districts
    dis = dis.assign(geometry=dis_geoms, name=[C.attr(a, "DISTRICT_NAME") for a in dis.attributes])
    dis["code"] = ["D-" + slug(n) for n in dis.name]
    assert dis.code.is_unique, "district names must be unique"
    for r in dis.itertuples():
        units.append({"code": r.code, "level": "DISTRICT", "name": r.name, "parent": "TG",
                      "geom": r.geometry, "srid": r.source_record_id})
    state = C._to_multi(C._polygonal_part(shapely.make_valid(shapely.union_all(dis_geoms))))
    units.append({"code": "TG", "level": "STATE", "name": "Telangana", "parent": None, "geom": state, "srid": None})

    # ---- villages: map their district names onto L5 districts by majority of representative points
    vil = vil.assign(geometry=vil_geoms)
    vil = vil[~vil.geometry.isna()].copy()
    for k in ("vlgcd11", "VILLAGE_NAME", "MANDAL_NAME", "DISTRICT_NAME", "OBJECTID"):
        vil[k] = [C.attr(a, k) or "" for a in vil.attributes]
    pts = gpd.GeoDataFrame(vil[["DISTRICT_NAME"]], geometry=vil.geometry.representative_point(), crs=C.WGS84)
    j = gpd.sjoin(pts, dis[["code", "geometry"]], how="left", predicate="within")
    dmap, agree = {}, {}
    for name, grp in j.groupby("DISTRICT_NAME"):
        cnt = Counter(grp.code.dropna())
        if not cnt:
            raise RuntimeError(f"village district {name!r} not inside any L5 district")
        best, n = cnt.most_common(1)[0]
        dmap[name] = best
        agree[name] = round(n / len(grp), 4)
    stats["village_district_name_map"] = {k: [v, agree[k]] for k, v in sorted(dmap.items())}
    vil["district_code"] = vil.DISTRICT_NAME.map(dmap)
    vil["mandal_code"] = ["M-" + d[2:] + "-" + slug(m) for d, m in zip(vil.district_code, vil.MANDAL_NAME)]

    # village codes
    codes = []
    groups = vil.groupby("vlgcd11")
    name_sets = {k: g[["VILLAGE_NAME", "MANDAL_NAME", "DISTRICT_NAME"]].drop_duplicates().shape[0] for k, g in groups}
    sizes = groups.size().to_dict()
    n_dissolved = n_suffixed = n_blank = 0
    for code, oid in zip(vil.vlgcd11, vil.OBJECTID):
        if not code:
            codes.append(f"TISV-{oid}")
            n_blank += 1
        elif sizes[code] == 1:
            codes.append(code)
        elif name_sets[code] == 1:
            codes.append(code)
            n_dissolved += 1
        else:
            codes.append(f"{code}/{oid}")
            n_suffixed += 1
    vil["code"] = codes
    stats["village_code_rules"] = {"blank_vlgcd11": n_blank, "rows_dissolved_same_code_same_name": n_dissolved,
                                   "rows_suffixed_shared_code": n_suffixed}

    vil = vil.sort_values("source_record_id")
    for code, g in vil.groupby("code", sort=True):
        geom = g.geometry.iloc[0] if len(g) == 1 else C._to_multi(C._polygonal_part(
            shapely.make_valid(shapely.union_all(g.geometry.values))))
        r = g.iloc[0]
        units.append({"code": code, "level": "VILLAGE", "name": r.VILLAGE_NAME, "parent": r.mandal_code,
                      "geom": geom, "srid": int(r.source_record_id)})

    # ---- mandals: dissolve villages
    n_m = 0
    for (dcode, mcode), g in vil.groupby(["district_code", "mandal_code"], sort=True):
        u = shapely.make_valid(shapely.union_all(g.geometry.values))
        units.append({"code": mcode, "level": "MANDAL", "name": g.MANDAL_NAME.iloc[0], "parent": dcode,
                      "geom": C._to_multi(C._polygonal_part(u)), "srid": None})
        n_m += 1
    stats["units"] = dict(Counter(u["level"] for u in units))
    return units, stats


def write_units(units: list[dict]) -> None:
    with tx() as c:
        c.execute(text("CREATE TEMP TABLE _au (code text, level text, name text, parent_code text, "
                       "wkb text, source_record_id bigint) ON COMMIT DROP"))
        cur = c.connection.driver_connection.cursor()
        with cur.copy("COPY _au FROM STDIN") as cp:
            for u in units:
                wkb = shapely.to_wkb(u["geom"], hex=True) if u["geom"] is not None else None
                cp.write_row((u["code"], u["level"], u["name"], u["parent"], wkb, u["srid"]))
        c.execute(text(
            "INSERT INTO admin_unit(code, level, name, parent_code, geom, source_record_id) "
            "SELECT code, level, name, parent_code, ST_SetSRID(ST_GeomFromWKB(decode(wkb,'hex')),4326), source_record_id "
            "FROM _au ON CONFLICT (code) DO UPDATE SET level=EXCLUDED.level, name=EXCLUDED.name, "
            "parent_code=EXCLUDED.parent_code, geom=EXCLUDED.geom, source_record_id=EXCLUDED.source_record_id "
            "WHERE (admin_unit.level, admin_unit.name, admin_unit.parent_code, admin_unit.source_record_id) "
            "IS DISTINCT FROM (EXCLUDED.level, EXCLUDED.name, EXCLUDED.parent_code, EXCLUDED.source_record_id) "
            "OR NOT ST_Equals(admin_unit.geom, EXCLUDED.geom)"))


def is_current() -> bool:
    """True when admin units exist and every source-backed unit points at the current L5/L10 snapshots."""
    with tx() as c:
        snaps = C.latest_snapshots(c, C.DIS) + C.latest_snapshots(c, C.VIL)
        if not snaps:
            return False
        n, stale = c.execute(text(
            "SELECT count(*), count(*) FILTER (WHERE u.source_record_id IS NOT NULL AND NOT EXISTS ("
            "  SELECT 1 FROM source_record r WHERE r.source_record_id=u.source_record_id "
            "  AND r.snapshot_id = ANY(CAST(:s AS uuid[])))) FROM admin_unit u"), {"s": snaps}).one()
        return n > 0 and stale == 0


def run(force: bool = False) -> dict:
    run_id = start_run("REGISTRY_ADMIN", {"force": force})
    try:
        if not force and is_current():
            stats = {"skipped": "admin units already built from the current L5/L10 snapshots (use --force to rebuild)"}
            finish_run(run_id, "OK", stats)
            return stats
        units, stats = build_units()
        write_units(units)
        with tx() as c:
            stats["invalid_after_write"] = c.execute(text(
                "SELECT count(*) FROM admin_unit WHERE geom IS NOT NULL AND NOT ST_IsValid(geom)")).scalar()
        finish_run(run_id, "OK", stats)
        return stats
    except Exception as e:
        finish_run(run_id, "FAILED", {"error": repr(e)})
        raise


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
