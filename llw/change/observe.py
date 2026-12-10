"""Per-asset, per-date observation statistics (table `observation`) — drives the dashboard time series.

For every S2 date: valid fraction of the governing geometry, open-water (W) area, class fractions of the valid
governing pixels (W, WV, V, S, F, I — F is always 0 per date, fill is a transition), mean indices, and the
observed water extent polygon (only when ≥ 50 % of the governing geometry is valid). For every S1 date: valid
fraction, water area and extent from the S1 water mask (water/not-water only). Areas are *observed* pixels only,
never extrapolated under cloud — the valid fraction is stored alongside so consumers can judge.
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import shapely
from sqlalchemy import text

from llw.change import landstate as LS
from llw.change.detect import polygonize
from llw.change.io import CellCache, CellGeometry, to_wgs84
from llw.ml import classes as C

_TAX = C.load_taxonomy()
CODES = [c.code for c in _TAX.classes]


def _extent_wkb(geo: CellGeometry, pos: np.ndarray, simplify_m: float = 5.0) -> str | None:
    if pos.size == 0:
        return None
    g = polygonize(geo, pos).simplify(simplify_m, preserve_topology=True)
    g = to_wgs84(g, geo.cell)
    if g.is_empty:
        return None
    if g.geom_type == "Polygon":
        g = shapely.MultiPolygon([g])
    if g.geom_type != "MultiPolygon":
        g = shapely.MultiPolygon([p for p in shapely.get_parts(g) if p.geom_type == "Polygon"])
    return shapely.to_wkb(g, hex=True)


def s2_rows(geo: CellGeometry, cache: CellCache, mode: str, collection: str, rows: list[int],
            extent_min_valid: float = 0.5) -> list[dict]:
    state, flags = cache.state(mode), cache.arr("s2_flags")
    idx = {n: cache.arr(f"s2_{n.lower()}") for n in ("MNDWI", "NDVI", "NDBI", "BSI")}
    scale = float(cache.meta["index_scale"])
    s2d = cache.s2_dates
    out = []
    for t in rows:
        st = np.asarray(state[t])
        vals = {n: np.asarray(a[t]) for n, a in idx.items()}
        for a in geo.assets:
            g = a.gov_pos
            if g.size == 0:
                continue
            s = st[g]
            v = s != C.IGNORE
            vf = float(v.mean())
            row = {"asset": a.info.asset_id, "d": s2d[t], "coll": collection, "vf": round(vf, 4),
                   "wa": None, "cf": None, "ix": None, "wkb": None}
            if v.sum() > 0 and vf >= 0.05:
                cnt = np.bincount(s[v], minlength=7)
                row["cf"] = json.dumps({code: round(float(cnt[_TAX.id_of(code)] / v.sum()), 4) for code in CODES})
                row["wa"] = float(cnt[C.W] * 100.0)
                ix = {n: round(float(vals[n][g][v].mean()) / scale, 4) for n in vals}
                ix["wet_area_m2"] = float((cnt[C.W] + cnt[C.WV]) * 100.0)
                ix["bright_share"] = round(float(((np.asarray(flags[t])[g] & LS.F_BRIGHT) > 0)[v].mean()), 4)
                if a.partial:   # valid_fraction / areas refer to the in-grid part of the governing geometry only
                    ix["asset_coverage"] = round(a.coverage, 4)
                row["ix"] = json.dumps(ix)
                if vf >= extent_min_valid:
                    row["wkb"] = _extent_wkb(geo, g[s == C.W])
            out.append(row)
    return out


def s1_rows(geo: CellGeometry, cache: CellCache, collection: str, rows: list[int]) -> list[dict]:
    if not cache.has("s1_code"):
        return []
    code, vv = cache.arr("s1_code"), cache.arr("s1_vv")
    s1d = cache.s1_dates
    out = []
    for t in rows:
        c = np.asarray(code[t])
        v_all = np.asarray(vv[t])
        for a in geo.assets:
            g = a.gov_pos
            if g.size == 0:
                continue
            cc = c[g]
            v = cc != LS.S1_INVALID
            vf = float(v.mean())
            row = {"asset": a.info.asset_id, "d": s1d[t], "coll": collection, "vf": round(vf, 4),
                   "wa": None, "cf": None, "ix": None, "wkb": None}
            if v.any():
                w = cc == LS.S1_WATER
                row["wa"] = float(w.sum() * 100.0)
                row["cf"] = json.dumps({"W": round(float(w.sum() / v.sum()), 4),
                                        "NOT_W": round(float(1 - w.sum() / v.sum()), 4)})
                ix = {"VV_mean_db": round(float(v_all[g][v].mean()) / 100.0, 2)}
                if a.partial:
                    ix["asset_coverage"] = round(a.coverage, 4)
                row["ix"] = json.dumps(ix)
                if vf >= 0.5:
                    row["wkb"] = _extent_wkb(geo, g[w])
            out.append(row)
    return out


def write_observations(c, rows: list[dict], run_id: str | None, batch: int = 2000) -> int:
    q = text("""
        INSERT INTO observation (asset_id, obs_date, collection, run_id, valid_fraction, water_area_m2,
                                 class_fractions, indices, water_extent)
        VALUES (CAST(:asset AS uuid), :d, :coll, CAST(:run AS uuid), :vf, :wa, CAST(:cf AS jsonb), CAST(:ix AS jsonb),
                CASE WHEN CAST(:wkb AS text) IS NULL THEN NULL ELSE ST_Multi(ST_GeomFromWKB(decode(CAST(:wkb AS text),'hex'),4326)) END)
        ON CONFLICT (asset_id, obs_date, collection) DO UPDATE SET run_id = EXCLUDED.run_id,
            valid_fraction = EXCLUDED.valid_fraction, water_area_m2 = EXCLUDED.water_area_m2,
            class_fractions = EXCLUDED.class_fractions, indices = EXCLUDED.indices, water_extent = EXCLUDED.water_extent""")
    n = 0
    for i in range(0, len(rows), batch):
        part = [dict(r, run=run_id) for r in rows[i:i + batch]]
        c.execute(q, part)
        n += len(part)
    return n


def date_rows(dates: list[date], start: date | None, end: date | None) -> list[int]:
    return [t for t, d in enumerate(dates) if (start is None or d >= start) and (end is None or d <= end)]
