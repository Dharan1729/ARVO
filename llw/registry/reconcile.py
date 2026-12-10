"""Step 4 — reconcile sources into canonical assets.

Pipeline (scope ``pilot`` = processing cells; ``state`` = everything loaded):

1. **Seeds** — every TGRAC L29 polygon intersecting the scope becomes an asset (MAPPED outline,
   governing by default). Invalid geometries are repaired with ``make_valid`` (polygonal parts kept);
   L29 records that duplicate an earlier seed (IoU ≥ 0.95) are merged into it (link
   ``auto_duplicate``), not turned into a second asset.
2. **Admin** — district/mandal/village by point-on-surface of the seed geometry in ``admin_unit``.
3. **Polygon matching** — L34, then BaseLayers L14, then SOI L32 and Satellite-2022 L31: candidate
   pairs from an STRtree (intersection ≥ 1 m²), scored by ``scoring.polygon_score`` in EPSG:32644,
   decided by greedy one-to-one assignment (best score first; an asset accepts at most one record per
   source and a record is accepted by at most one asset — a second ≥ ACCEPT pair is downgraded to
   PROPOSED with ``conflict`` in ``match_detail``).
4. **Coverage union** — L34 and L14 polygons intersecting the scope with no ACCEPTED/PROPOSED link to
   any asset become new assets (seeded by their own MAPPED outline), L34 first, then L14 (which is
   matched against L34-seeded assets before its own orphans are created).
5. **Points** — Jal Dharohar census points within 30 m of an asset (``scoring.point_score``),
   one-to-one greedy.
6. **HMDA lake list** — no geometry: matched by village + name only (``scoring.hmda_score``);
   auto-accepted only for a high, unambiguous name match, otherwise PROPOSED.
7. **Write** (one transaction) — assets upserted by ``asset_code`` (codes re-used through
   ``asset.seed_key``), links upserted without overriding human decisions, identifiers from ACCEPTED
   links only.

Run: ``python -m llw.registry.reconcile --scope pilot`` (``--dry-run`` computes and reports only).
"""
from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from sqlalchemy import text
from sqlalchemy.engine import Connection

from llw.db import finish_run, start_run, tx
from llw.registry import common as C
from llw.registry import scoring as S
from llw.registry.names import name_kind, name_similarity, normalise_name, village_similarity

NAME_FIELD = {C.L29: "WB_Name", C.L34: "TANK_N"}
VILLAGE_FIELDS = {C.L29: ("Village", "VILLAGE_NA"), C.L34: ("DMV_N",)}
NATIVE_ID_ATTR = {C.JD: "unique_id", C.HMDA: "LakeID"}     # identifier value differs from native_id
PRIORITY_ZONES = ("GHMC", "ORR", "HMDA")
GOVERNING_REASON = "mapped outline — no notified FTL available"
MIN_OVERLAP_M2 = 1.0


@dataclass
class Asset:
    seed_key: str
    seed_source: str
    seed_record_id: int
    seed_native: str
    attrs: dict
    geom: object                     # EPSG:4326 MultiPolygon (repaired)
    geom_m: object                   # EPSG:32644
    order: tuple
    cell_id: str | None = None
    admin: dict = field(default_factory=dict)
    names: list[str] = field(default_factory=list)
    villages: list[str] = field(default_factory=list)
    vlgcd11: str | None = None


@dataclass
class Link:
    seed_key: str
    source_id: str
    source_record_id: int
    native_id: str
    method: str
    score: float
    iou: float | None
    decision: str
    detail: dict
    attrs: dict | None = None


# ============================================================ helpers
def _metric(geoms) -> np.ndarray:
    return gpd.GeoSeries(geoms, crs=C.WGS84).to_crs(C.METRIC_CRS).values


def _load_polygons(c: Connection, source: str, area_wkt: str | None, repairs: Counter,
                   ids: list[int] | None = None) -> gpd.GeoDataFrame:
    g = C.read_records(c, source, area_wkt, ids=ids)
    fixed, n_rep, n_empty = C.polygonal_make_valid(g.geometry.values)
    repairs[f"{source}.make_valid"] += n_rep
    repairs[f"{source}.emptied_after_repair"] += n_empty
    repairs[f"{source}.null_geometry"] += int(g.geometry.isna().sum())
    g = g.set_geometry(gpd.GeoSeries(fixed, crs=C.WGS84))
    g = g[~g.geometry.isna()].copy()
    g["geom_m"] = _metric(g.geometry.values)
    return g.reset_index(drop=True)


def _names_of(source: str, attrs: dict) -> list[str]:
    f = NAME_FIELD.get(source)
    v = C.attr(attrs, f) if f else None
    return [v] if v else []


def _villages_of(source: str, attrs: dict) -> list[str]:
    return list(dict.fromkeys(v for f in VILLAGE_FIELDS.get(source, ()) if (v := C.attr(attrs, f))))


def _clean(v):
    """JSON-safe scalar: numpy → python, NaN → None."""
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if np.isnan(v) else round(float(v), 4)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def _best(vals) -> float | None:
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def infer_kind(seed_source: str, attrs: dict, names: list[str]) -> str:
    """asset_kind from source category and name words (documented precedence):
    1. L29 ``WBC`` = 'Reservoirs' → RESERVOIR;
    2. name word: kunta → KUNTA; cheruvu/cheru/tank → TANK; reservoir → RESERVOIR; pond → POND;
    3. category says tank (L29 WBC '... Tanks', L34 T_TYPE '... Tanks', BASE14 'Reservoir/Tanks') → TANK;
    4. else LAKE."""
    wbc = (C.attr(attrs, "WBC") or "").lower()
    if seed_source == C.L29 and wbc == "reservoirs":
        return "RESERVOIR"
    for n in names:
        k = name_kind(n)
        if k:
            return k
        low = n.lower()
        if "reservoir" in low:
            return "RESERVOIR"
        if re.search(r"\bponds?\b", low):
            return "POND"
    cat = " ".join(filter(None, [wbc, (C.attr(attrs, "T_TYPE") or "").lower(),
                                 (C.attr(attrs, "Descr_2") or "").lower()]))
    if "tank" in cat:
        return "TANK"
    return "LAKE"


def _status_values(attrs: dict) -> list[str]:
    return [v for k in ("WBS_2011", "WBS_2023") if (v := C.attr(attrs, k))]


def compute_priority(admin_zone: str | None, statuses: list[str], jd_encroached: bool) -> int:
    """1 = GHMC/ORR/HMDA zone or any built-up status; 2 = any encroachment status (TGRAC or census);
    3 = otherwise."""
    if (admin_zone in PRIORITY_ZONES) or any("built-up" in s.lower() for s in statuses):
        return 1
    if jd_encroached or any("encroach" in s.lower() for s in statuses):
        return 2
    return 3


# ============================================================ matching
def _polygon_pairs(assets: list[Asset], recs: gpd.GeoDataFrame) -> pd.DataFrame:
    if not assets or recs.empty:
        return pd.DataFrame(columns=["ia", "ir", "inter", "iou", "cont"])
    A = np.array([a.geom_m for a in assets], dtype=object)
    tree = shapely.STRtree(recs.geom_m.values)
    ia, ir = tree.query(A, predicate="intersects")
    ga, gr = A[ia], recs.geom_m.values[ir]
    inter = shapely.area(shapely.intersection(ga, gr))
    aa, ar = shapely.area(ga), shapely.area(gr)
    keep = inter >= MIN_OVERLAP_M2
    ia, ir, inter, aa, ar = ia[keep], ir[keep], inter[keep], aa[keep], ar[keep]
    iou = np.clip(inter / (aa + ar - inter), 0, 1)
    cont = np.clip(inter / np.minimum(aa, ar), 0, 1)
    return pd.DataFrame({"ia": ia, "ir": ir, "inter": inter, "iou": iou, "cont": cont})


def _greedy(pairs: pd.DataFrame, a_key: str = "ia", r_key: str = "ir") -> list[tuple[int, str, dict]]:
    """One-to-one greedy assignment over scored pairs. Returns (row index, decision, extra detail)."""
    out = []
    used_a, used_r = set(), set()
    order = pairs.sort_values(["score", a_key, r_key], ascending=[False, True, True])
    for idx, row in order.iterrows():
        d = S.decide(row.score)
        extra = {}
        if d == "ACCEPTED":
            if row[a_key] in used_a or row[r_key] in used_r:
                d = "PROPOSED"
                extra["conflict"] = ("asset already accepted another record of this source"
                                     if row[a_key] in used_a else "record already accepted by another asset")
            else:
                used_a.add(row[a_key])
                used_r.add(row[r_key])
        out.append((idx, d, extra))
    return out


def score_polygon_pairs(assets: list[Asset], recs: gpd.GeoDataFrame, source: str) -> pd.DataFrame:
    """All overlapping (asset, record) pairs with iou, containment, name/village similarity and score."""
    pairs = _polygon_pairs(assets, recs)
    if pairs.empty:
        return pairs.assign(score=[], name_sim=[], village_sim=[])
    scores, nsims, vsims = [], [], []
    for r in pairs.itertuples():
        a = assets[r.ia]
        ra = recs.attributes.iat[r.ir]
        ns = _best(name_similarity(x, y) for x in a.names for y in _names_of(source, ra))
        vs = _best(village_similarity(x, y) for x in a.villages for y in _villages_of(source, ra))
        nsims.append(ns)
        vsims.append(vs)
        scores.append(S.polygon_score(float(r.iou), float(r.cont), ns, vs))
    pairs["score"], pairs["name_sim"], pairs["village_sim"] = scores, nsims, vsims
    return pairs


def match_polygons(assets: list[Asset], recs: gpd.GeoDataFrame, source: str) -> list[Link]:
    pairs = score_polygon_pairs(assets, recs, source)
    if pairs.empty:
        return []
    links = []
    for idx, d, extra in _greedy(pairs):
        r = pairs.loc[idx]
        a, rec = assets[int(r.ia)], recs.iloc[int(r.ir)]
        detail = {"iou": round(float(r.iou), 4), "containment": round(float(r.cont), 4),
                  "overlap_m2": round(float(r.inter), 1), "name_sim": r.name_sim, "village_sim": r.village_sim,
                  "weights": {"iou": S.W_IOU, "containment": S.W_CONT, "name": S.W_NAME, "village": S.W_VILLAGE,
                              "iou_ref": S.IOU_REF}, **extra}
        links.append(Link(a.seed_key, source, int(rec.source_record_id), rec.native_id, "auto_polygon_score",
                          float(r.score), round(float(r.iou), 3), d, detail, rec.attributes))
    return links


def match_points(assets: list[Asset], pts: gpd.GeoDataFrame) -> list[Link]:
    if not assets or pts.empty:
        return []
    A = np.array([a.geom_m for a in assets], dtype=object)
    tree = shapely.STRtree(pts.geom_m.values)
    ia, ip = tree.query(A, predicate="dwithin", distance=S.POINT_MAX_DIST_M)
    if len(ia) == 0:
        return []
    dist = shapely.distance(A[ia], pts.geom_m.values[ip])
    rows = []
    for i, p, d in zip(ia, ip, dist):
        a, pa = assets[i], pts.attributes.iat[p]
        jd_code = C.attr(pa, "village_code")
        if jd_code and a.vlgcd11 and jd_code == a.vlgcd11:
            vs, how = 1.0, "village_code"
        else:
            vs = _best(village_similarity(x, y) for x in a.villages
                       for y in (C.attr(pa, "village"), C.attr(pa, "village_nwic")))
            how = "village_name" if vs is not None else None
        rows.append({"ia": i, "ir": p, "dist": float(d), "village_sim": vs, "village_how": how,
                     "score": S.point_score(float(d), vs)})
    pairs = pd.DataFrame(rows)
    links = []
    for idx, dcs, extra in _greedy(pairs):
        r = pairs.loc[idx]
        a, rec = assets[int(r.ia)], pts.iloc[int(r.ir)]
        detail = {"distance_m": round(r.dist, 2), "inside": bool(r.dist == 0), "village_sim": r.village_sim,
                  "village_basis": r.village_how, "weights": {"distance": S.W_DIST, "village": S.W_PT_VILLAGE},
                  **extra}
        links.append(Link(a.seed_key, C.JD, int(rec.source_record_id), rec.native_id, "auto_point_distance_village",
                          float(r.score), None, dcs, detail, rec.attributes))
    return links


def match_hmda(assets: list[Asset], hmda: gpd.GeoDataFrame, accepted_names: dict[str, list[str]]) -> list[Link]:
    """Name + village matching of the HMDA lake list (no geometry), blocked by district."""
    if hmda.empty:
        return []
    h = pd.DataFrame({
        "i": range(len(hmda)),
        "district": [C.attr(a, "District") for a in hmda.attributes],
        "village": [C.attr(a, "Village") for a in hmda.attributes],
        "name": [C.attr(a, "Name of the lake") for a in hmda.attributes],
    })
    h = h[h.name.notna() & h.village.notna()]
    by_district: dict[str, pd.DataFrame] = {d: g for d, g in h.groupby("district")}
    district_ok: dict[tuple, bool] = {}
    village_hits: dict[tuple, list[tuple[int, str, float]]] = {}   # (asset district, village) → [(row, name, vs)]

    def rows_for(adist: str, vill: str) -> list[tuple[int, str, float]]:
        key = (adist, vill)
        if key not in village_hits:
            hits = []
            for hd, g in by_district.items():
                dk = (hd, adist)
                if dk not in district_ok:
                    district_ok[dk] = (village_similarity(hd, adist) or 0) >= 0.75
                if not district_ok[dk]:
                    continue
                for r in g.itertuples():
                    vs = village_similarity(r.village, vill)
                    if vs is not None and vs >= S.HMDA_MIN_VILLAGE:
                        hits.append((r.i, r.name, vs))
            village_hits[key] = hits
        return village_hits[key]

    cand = []
    for ai, a in enumerate(assets):
        names = list(dict.fromkeys(a.names + accepted_names.get(a.seed_key, [])))
        names = [n for n in names if normalise_name(n)]
        adist = a.admin.get("district_name")
        if not names or not a.villages or not adist:
            continue
        best_vs: dict[int, tuple[str, float]] = {}
        for v in a.villages:
            for ri, rname, vs in rows_for(adist, v):
                if ri not in best_vs or vs > best_vs[ri][1]:
                    best_vs[ri] = (rname, vs)
        for ri, (rname, vs) in best_vs.items():
            ns = _best(name_similarity(rname, n) for n in names)
            if ns is None or ns < S.HMDA_MIN_NAME:
                continue
            cand.append({"ia": ai, "ir": ri, "name_sim": ns, "village_sim": vs, "score": S.hmda_score(ns, vs)})
    if not cand:
        return []
    pairs = pd.DataFrame(cand)
    strong = (pairs.name_sim >= S.HMDA_ACCEPT_NAME) & (pairs.village_sim >= S.HMDA_ACCEPT_VILLAGE)
    n_by_a = pairs[strong].groupby("ia").size()
    n_by_r = pairs[strong].groupby("ir").size()
    links = []
    for r in pairs.itertuples():
        a, rec = assets[int(r.ia)], hmda.iloc[int(r.ir)]
        unique = n_by_a.get(r.ia, 0) == 1 and n_by_r.get(r.ir, 0) == 1
        ok = bool(r.name_sim >= S.HMDA_ACCEPT_NAME and r.village_sim >= S.HMDA_ACCEPT_VILLAGE and unique)
        detail = {"name_sim": r.name_sim, "village_sim": r.village_sim, "unique_strong_match": unique,
                  "hmda_name": C.attr(rec.attributes, "Name of the lake"), "hmda_village": C.attr(rec.attributes, "Village"),
                  "rule": "ACCEPTED only if name ≥ %.2f, village ≥ %.2f and unique both ways; else PROPOSED"
                          % (S.HMDA_ACCEPT_NAME, S.HMDA_ACCEPT_VILLAGE)}
        links.append(Link(a.seed_key, C.HMDA, int(rec.source_record_id), rec.native_id, "auto_name_village",
                          float(r.score), None, "ACCEPTED" if ok else "PROPOSED", detail, rec.attributes))
    return links


# ============================================================ seeds
def _make_assets(recs: gpd.GeoDataFrame, source: str) -> list[Asset]:
    out = []
    for r in recs.itertuples():
        out.append(Asset(seed_key=f"{source}:{r.native_id}", seed_source=source, seed_record_id=int(r.source_record_id),
                         seed_native=r.native_id, attrs=r.attributes, geom=r.geometry, geom_m=r.geom_m,
                         order=({C.L29: 0, C.L34: 1, C.B14: 2}[source], C.native_sort_key(r.native_id)),
                         names=_names_of(source, r.attributes), villages=_villages_of(source, r.attributes),
                         vlgcd11=C.attr(r.attributes, "vlgcd11")))
    out.sort(key=lambda a: a.order)
    return out


def _dedupe_seeds(seeds: list[Asset]) -> tuple[list[Asset], list[Link]]:
    """Merge seeds of one source that are the same feature (IoU ≥ DUPLICATE_IOU) into the first."""
    if len(seeds) < 2:
        return seeds, []
    G = np.array([s.geom_m for s in seeds], dtype=object)
    tree = shapely.STRtree(G)
    i, j = tree.query(G, predicate="intersects")
    m = i < j
    i, j = i[m], j[m]
    inter = shapely.area(shapely.intersection(G[i], G[j]))
    iou = inter / (shapely.area(G[i]) + shapely.area(G[j]) - inter)
    parent = list(range(len(seeds)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, v in zip(i, j, iou):
        if v >= S.DUPLICATE_IOU:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    keep, links = [], []
    for k, s in enumerate(seeds):
        root = find(k)
        if root == k:
            keep.append(s)
        else:
            p = seeds[root]
            g1, g2 = p.geom_m, s.geom_m
            it = shapely.area(shapely.intersection(g1, g2))
            v = it / (shapely.area(g1) + shapely.area(g2) - it)
            links.append(Link(p.seed_key, s.seed_source, s.seed_record_id, s.seed_native, "auto_duplicate",
                              1.0, round(float(v), 3), "ACCEPTED",
                              {"duplicate_of": p.seed_key, "iou": round(float(v), 4),
                               "rule": f"same-source records with IoU ≥ {S.DUPLICATE_IOU} merged"}, s.attrs))
    return keep, links


def _assign_cells(assets: list[Asset], cells: gpd.GeoDataFrame) -> None:
    if cells.empty:
        return
    for a in assets:
        if a.cell_id:
            continue
        ov = shapely.area(shapely.intersection(cells.geom_m.values, a.geom_m))
        if ov.max() >= MIN_OVERLAP_M2:
            a.cell_id = cells.cell_id.iat[int(np.argmax(ov))]


def _assign_admin(c: Connection, assets: list[Asset]) -> int:
    """Village/mandal/district of each asset by point-on-surface; returns # not located."""
    todo = [a for a in assets if not a.admin]
    if not todo:
        return 0
    pts = shapely.point_on_surface(np.array([a.geom for a in todo], dtype=object))
    env = shapely.box(*shapely.MultiPoint(list(pts)).bounds).buffer(0.01)
    rows = c.execute(text(
        "SELECT v.code vc, v.name vn, m.code mc, m.name mn, d.code dc, d.name dn, ST_AsBinary(v.geom) wkb "
        "FROM admin_unit v LEFT JOIN admin_unit m ON m.code=v.parent_code LEFT JOIN admin_unit d ON d.code=m.parent_code "
        "WHERE v.level='VILLAGE' AND ST_Intersects(v.geom, ST_GeomFromText(:e, 4326))"), {"e": env.wkt}).all()
    if not rows:
        return len(todo)
    vg = shapely.from_wkb([bytes(r.wkb) for r in rows])
    tree = shapely.STRtree(vg)
    ip, iv = tree.query(pts, predicate="within")
    hit = {}
    for p, v in zip(ip, iv):
        hit.setdefault(p, v)   # villages do not overlap; first hit
    missing = 0
    for k, a in enumerate(todo):
        if k not in hit:
            missing += 1
            continue
        r = rows[hit[k]]
        a.admin = {"village_code": r.vc, "village_name": r.vn, "mandal_code": r.mc, "mandal_name": r.mn,
                   "district_code": r.dc, "district_name": r.dn}
        if r.vn and r.vn not in a.villages:  # admin village name joins the attribute village names
            a.villages.append(r.vn)
        if not a.vlgcd11 and r.vc and r.vc.isdigit():
            a.vlgcd11 = r.vc
    return missing


def _seed_link(a: Asset) -> Link:
    return Link(a.seed_key, a.seed_source, a.seed_record_id, a.seed_native, "seed", 1.0, 1.0, "ACCEPTED",
                {"rule": "record that created the asset (governing MAPPED outline)"}, a.attrs)


# ============================================================ orchestration
HALO_LINK_DEG = 0.0006      # ≈ 65 m: polygons this close can share a candidate (overlap or a JD point ≤ 30 m from both)
JD_DEG = 0.0003             # ≈ 33 m search radius for census points (exact 30 m test done in metres)
HALO_MAX_ROUNDS = 25


def halo(c: Connection, cells_wkt: list[str]) -> tuple[dict[str, list[int]], dict]:
    """Records whose reconciliation can influence assets in the cells (pilot scope).

    Transitive closure, from the cells, of polygon-source records lying within ``HALO_LINK_DEG`` of one
    another: reconciling this closure exactly as the statewide run would makes pilot results equal to
    the statewide results restricted to the cells (candidates, one-to-one competition and orphan
    status only involve features that overlap or share a nearby census point). Plus census points
    within ``JD_DEG`` of any closure polygon.
    """
    snaps = {s: C.latest_snapshots(c, s) for s in (C.L29, *C.POLYGON_MATCH_SOURCES, C.JD)}
    poly_snaps = [x for s in (C.L29, *C.POLYGON_MATCH_SOURCES) for x in snaps[s]]
    c.execute(text("CREATE TEMP TABLE IF NOT EXISTS _halo (source_record_id bigint PRIMARY KEY) ON COMMIT DROP"))
    c.execute(text("TRUNCATE _halo"))
    c.execute(text("CREATE TEMP TABLE IF NOT EXISTS _frontier (source_record_id bigint) ON COMMIT DROP"))
    c.execute(text("TRUNCATE _frontier"))
    seed = c.execute(text(
        "INSERT INTO _halo SELECT r.source_record_id FROM source_record r, "
        "  unnest(CAST(:cells AS text[])) w WHERE r.snapshot_id = ANY(CAST(:s AS uuid[])) "
        "  AND ST_DWithin(r.geom, ST_GeomFromText(w, 4326), :d) ON CONFLICT DO NOTHING RETURNING source_record_id"),
        {"cells": cells_wkt, "s": poly_snaps, "d": HALO_LINK_DEG}).scalars().all()
    c.execute(text("INSERT INTO _frontier SELECT unnest(CAST(:i AS bigint[]))"), {"i": list(seed)})
    rounds, capped = 0, False
    while True:
        rounds += 1
        new = c.execute(text(
            "INSERT INTO _halo SELECT DISTINCT r.source_record_id FROM _frontier f "
            "JOIN source_record g ON g.source_record_id = f.source_record_id "
            "JOIN source_record r ON r.geom && ST_Expand(g.geom, :d) AND ST_DWithin(r.geom, g.geom, :d) "
            "WHERE r.snapshot_id = ANY(CAST(:s AS uuid[])) ON CONFLICT DO NOTHING RETURNING source_record_id"),
            {"s": poly_snaps, "d": HALO_LINK_DEG}).scalars().all()
        c.execute(text("TRUNCATE _frontier"))
        if not new:
            break
        if rounds >= HALO_MAX_ROUNDS:
            capped = True
            break
        c.execute(text("INSERT INTO _frontier SELECT unnest(CAST(:i AS bigint[]))"), {"i": list(new)})
    rows = c.execute(text(
        "SELECT s.source_id, array_agg(h.source_record_id) FROM _halo h JOIN source_record r USING (source_record_id) "
        "JOIN source_snapshot s USING (snapshot_id) GROUP BY 1")).all()
    ids = {k: list(v) for k, v in rows}
    ids[C.JD] = list(c.execute(text(
        "SELECT DISTINCT r.source_record_id FROM _halo h JOIN source_record g USING (source_record_id) "
        "JOIN source_record r ON r.geom && ST_Expand(g.geom, :d) AND ST_DWithin(r.geom, g.geom, :d) "
        "WHERE r.snapshot_id = ANY(CAST(:s AS uuid[]))"), {"s": snaps[C.JD], "d": JD_DEG}).scalars().all())
    st = {"rounds": rounds, "capped": capped, "records": {k: len(v) for k, v in sorted(ids.items())}}
    if capped:
        C.log.warning("halo closure capped after %d rounds; pilot results may differ marginally from state", rounds)
    return ids, st


def build(scope: str) -> tuple[list[Asset], list[Link], dict]:
    """Reconcile. ``state``: all records. ``pilot``: the halo of the cells, reconciled exactly like the
    statewide run; only assets overlapping a cell (≥ 1 m²) and their links are returned."""
    t0 = time.time()
    stats: dict = {"scope": scope}
    repairs: Counter = Counter()
    links: list[Link] = []
    with tx() as c:
        crow = c.execute(text("SELECT cell_id, ST_AsText(geom) AS wkt FROM processing_cell ORDER BY cell_id")).all()
        if not crow and scope == "pilot":
            raise RuntimeError("processing_cell is empty; run the 'cells' step first")
        cells = gpd.GeoDataFrame({"cell_id": [r.cell_id for r in crow]},
                                 geometry=gpd.GeoSeries.from_wkt([r.wkt for r in crow], crs=C.WGS84))
        cells["geom_m"] = _metric(cells.geometry.values)
        ids = None
        if scope == "pilot":
            ids, stats["halo"] = halo(c, [r.wkt for r in crow])

        def load(src: str) -> gpd.GeoDataFrame:
            return _load_polygons(c, src, None, repairs, ids.get(src, []) if ids is not None else None)

        # 1. seeds from L29
        l29 = load(C.L29)
        seeds = _make_assets(l29, C.L29)
        assets, dup = _dedupe_seeds(seeds)
        links += dup
        stats["l29_duplicates_merged"] = len(dup)
        _assign_admin(c, assets)     # admin village names feed the village-similarity components

        # 2-4. polygon sources (+ coverage union for L34 and L14)
        new_from: dict[str, list[Asset]] = {}
        for src in C.POLYGON_MATCH_SOURCES:
            recs = load(src)
            lk = match_polygons(assets, recs, src)
            links += lk
            if src in (C.L34, C.B14):
                linked = {l.source_record_id for l in lk if l.decision in ("ACCEPTED", "PROPOSED")}
                new, dup = _dedupe_seeds(_make_assets(recs[~recs.source_record_id.isin(linked)], src))
                links += dup
                _assign_admin(c, new)
                new_from[src] = new
                assets += new

        # 5. Jal Dharohar points
        jd = C.read_records(c, C.JD, None, ids=ids.get(C.JD, []) if ids is not None else None)
        jd = jd[~jd.geometry.isna()].reset_index(drop=True)
        jd["geom_m"] = _metric(jd.geometry.values)
        links += match_points(assets, jd)

        # cells; pilot keeps only assets overlapping a cell (the rest of the halo only competed)
        _assign_cells(assets, cells)
        stats["halo_assets_outside_cells"] = sum(1 for a in assets if not a.cell_id) if scope == "pilot" else None
        if scope == "pilot":
            keep = {a.seed_key for a in assets if a.cell_id}
            assets = [a for a in assets if a.seed_key in keep]
            links = [l for l in links if l.seed_key in keep]
        missing_admin = sum(1 for a in assets if not a.admin)

        # 6. HMDA list (names from accepted L34 links help where L29 is unnamed)
        acc_names: dict[str, list[str]] = defaultdict(list)
        for l in links:
            if l.decision == "ACCEPTED" and l.source_id == C.L34 and (n := C.attr(l.attrs, "TANK_N")):
                acc_names[l.seed_key].append(n)
        hmda = C.read_records(c, C.HMDA, None, with_geom=False)
        links += match_hmda(assets, hmda, acc_names)

    kept = {a.seed_key for a in assets}
    stats["l29_seeds"] = sum(1 for a in assets if a.seed_source == C.L29)
    stats["new_assets_from"] = {s: sum(1 for a in v if a.seed_key in kept) for s, v in new_from.items()}
    links = [_seed_link(a) for a in assets] + links
    stats["assets"] = len(assets)
    stats["assets_not_located_in_admin"] = missing_admin
    stats["geometry_repairs"] = {k: v for k, v in sorted(repairs.items()) if v}
    stats["build_seconds"] = round(time.time() - t0, 1)
    return assets, links, stats


# ============================================================ derived attributes
def _asset_rows(assets: list[Asset], links: list[Link], scope: str, zone_of: dict[str, str | None]) -> list[dict]:
    by_asset: dict[str, list[Link]] = defaultdict(list)
    for l in links:
        by_asset[l.seed_key].append(l)
    rows = []
    for a in assets:
        acc = [l for l in by_asset[a.seed_key] if l.decision == "ACCEPTED"]
        acc_l34_names = [n for l in acc if l.source_id == C.L34 for n in [C.attr(l.attrs, "TANK_N")] if n]
        acc_hmda_names = [n for l in acc if l.source_id == C.HMDA for n in [C.attr(l.attrs, "Name of the lake")] if n]
        names = a.names + acc_l34_names + acc_hmda_names
        statuses = _status_values(a.attrs) if a.seed_source == C.L29 else []
        statuses += [s for l in acc if l.source_id == C.L29 and l.method == "auto_duplicate" for s in _status_values(l.attrs)]
        jd_enc = any(C.attr(l.attrs, "waterbody_encroached") == "Yes" for l in acc if l.source_id == C.JD)
        zone = C.attr(a.attrs, "Admin") if a.seed_source == C.L29 else None
        zone = zone or zone_of.get(a.seed_key)
        ref = None
        if a.seed_source == C.L29:
            ref = {k: C.attr(a.attrs, k) for k in ("WBS_2011", "WBS_2023", "Admin", "WBCP")}
            ref["_source"] = f"{C.L29} FID {a.seed_native} (TGRAC interpretation; not ground truth)"
        rows.append({
            "seed_key": a.seed_key, "cell_id": a.cell_id, "kind": infer_kind(a.seed_source, a.attrs, names),
            "primary_name": names[0] if names else None,
            "district_code": a.admin.get("district_code"), "mandal_code": a.admin.get("mandal_code"),
            "village_code": a.admin.get("village_code"), "district_name": a.admin.get("district_name"),
            "mandal_name": a.admin.get("mandal_name"), "village_name": a.admin.get("village_name"),
            "priority": compute_priority(zone, statuses, jd_enc),
            "reference_status": json.dumps(ref, ensure_ascii=False) if ref else None,
            "monitoring_state": "MONITORED" if scope == "pilot" else "DRAFT",
            "governing_reason": GOVERNING_REASON, "order": a.order,
        })
    return rows


def _zones(c: Connection, assets: list[Asset]) -> dict[str, str | None]:
    """HMDA/ORR/GHMC zone (TIS L27) of each asset's point-on-surface; most specific wins."""
    z = C.read_records(c, C.L27)
    if z.empty or not assets:
        return {}
    pts = shapely.point_on_surface(np.array([a.geom for a in assets], dtype=object))
    rank = {"GHMC": 0, "ORR": 1, "HMDA": 2}
    out = {}
    zg, zn = shapely.make_valid(z.geometry.values), [C.attr(a, "Admin") for a in z.attributes]
    for a, p in zip(assets, pts):
        hits = [zn[k] for k in range(len(zg)) if zn[k] and shapely.contains(zg[k], p)]
        out[a.seed_key] = min(hits, key=lambda v: rank.get(v, 9)) if hits else None
    return out


def _identifiers(a_links: list[Link]) -> list[tuple[str, str, str, int]]:
    out = []
    for l in a_links:
        if l.decision != "ACCEPTED":
            continue
        scheme = C.ID_SCHEME.get(l.source_id)
        if scheme:
            val = C.attr(l.attrs, NATIVE_ID_ATTR[l.source_id]) if l.source_id in NATIVE_ID_ATTR else l.native_id
            if val:
                out.append((l.seed_key, scheme, val, l.source_record_id))
        sv = None
        if l.source_id == C.L29:
            sv = C.attr(l.attrs, "Base_Syno")
        elif l.source_id == C.JD:
            sv = C.attr(l.attrs, "khasra_number")
        if sv:
            out.append((l.seed_key, "SURVEY_NO", sv, l.source_record_id))
    return out


# ============================================================ write
def _codes(c: Connection, rows: list[dict]) -> None:
    existing = dict(c.execute(text("SELECT seed_key, asset_code FROM asset WHERE seed_key = ANY(:k)"),
                              {"k": [r["seed_key"] for r in rows]}).all())
    nxt: dict[str, int] = {}
    for r in sorted(rows, key=lambda r: r["order"]):
        if r["seed_key"] in existing:
            r["asset_code"] = existing[r["seed_key"]]
            continue
        if r["cell_id"]:
            prefix, width = f"TG-{r['cell_id']}", 4
        else:
            d = (r["district_code"] or "D-XX")[2:]
            prefix, width = f"TG-{d}", 5
        if prefix not in nxt:
            mx = c.execute(text("SELECT max(substring(asset_code from :rx)::int) FROM asset WHERE asset_code ~ :rx2"),
                           {"rx": f"^{re.escape(prefix)}-([0-9]+)$", "rx2": f"^{re.escape(prefix)}-[0-9]+$"}).scalar()
            nxt[prefix] = (mx or 0) + 1
        r["asset_code"] = f"{prefix}-{nxt[prefix]:0{width}d}"
        nxt[prefix] += 1


def write(assets: list[Asset], links: list[Link], scope: str) -> dict:
    st: dict = {}
    with tx(actor=C.ACTOR) as c:
        rows = _asset_rows(assets, links, scope, _zones(c, assets))
        _codes(c, rows)
        cur = c.connection.driver_connection.cursor()
        c.execute(text("CREATE TEMP TABLE _a (asset_code text, seed_key text, kind asset_kind, primary_name text, "
                       "district_code text, mandal_code text, village_code text, district_name text, mandal_name text, "
                       "village_name text, cell_id text, governing_reason text, monitoring_state text, priority smallint, "
                       "reference_status jsonb) ON COMMIT DROP"))
        cols = ["asset_code", "seed_key", "kind", "primary_name", "district_code", "mandal_code", "village_code",
                "district_name", "mandal_name", "village_name", "cell_id", "governing_reason", "monitoring_state",
                "priority", "reference_status"]
        with cur.copy(f"COPY _a ({','.join(cols)}) FROM STDIN") as cp:
            for r in rows:
                cp.write_row([r[k] for k in cols])
        upd = ", ".join(f"{k}=EXCLUDED.{k}" for k in cols if k not in ("asset_code", "monitoring_state"))
        res = c.execute(text(
            f"INSERT INTO asset ({','.join(cols)}) SELECT {','.join(cols)} FROM _a "
            f"ON CONFLICT (asset_code) DO UPDATE SET {upd}, valid_to = NULL, monitoring_state = CASE "
            "  WHEN asset.valid_to IS NOT NULL THEN EXCLUDED.monitoring_state "   # auto-retired seed is back
            "  WHEN asset.monitoring_state IN ('PAUSED','RETIRED') THEN asset.monitoring_state "
            "  WHEN EXCLUDED.monitoring_state = 'DRAFT' THEN asset.monitoring_state "
            "  ELSE EXCLUDED.monitoring_state END "
            f"WHERE ({','.join('asset.' + k for k in cols)}) IS DISTINCT FROM "
            f"({','.join('EXCLUDED.' + k for k in cols)}) OR asset.valid_to IS NOT NULL "
            "RETURNING (xmax = 0) AS inserted"))
        ins = [r.inserted for r in res]
        st["assets_inserted"], st["assets_updated"] = sum(ins), len(ins) - sum(ins)

        # Retire (never delete) current assets of this scope that the run no longer produces, e.g. a former
        # orphan that now matches another asset. Code stays reserved; boundaries are closed (valid_to).
        scope_sql = "cell_id IS NOT NULL" if scope == "pilot" else "TRUE"
        retired = c.execute(text(
            f"UPDATE asset SET valid_to = now(), monitoring_state = 'RETIRED' WHERE {scope_sql} AND valid_to IS NULL "
            "AND seed_key IS NOT NULL AND NOT (seed_key = ANY(:k)) RETURNING asset_id, asset_code"),
            {"k": [r["seed_key"] for r in rows]}).all()
        if retired:
            c.execute(text("UPDATE asset_boundary SET valid_to = now() WHERE valid_to IS NULL AND asset_id = ANY(:a)"),
                      {"a": [r.asset_id for r in retired]})
        st["assets_retired"] = [r.asset_code for r in retired]

        # links
        c.execute(text("CREATE TEMP TABLE _l (seed_key text, source_record_id bigint, match_method text, "
                       "match_score numeric(4,3), iou numeric(4,3), decision text, match_detail jsonb) ON COMMIT DROP"))
        with cur.copy("COPY _l FROM STDIN") as cp:
            for l in links:
                cp.write_row((l.seed_key, l.source_record_id, l.method, round(l.score, 3),
                              None if l.iou is None else round(l.iou, 3), l.decision,
                              json.dumps(_clean(l.detail), ensure_ascii=False)))
        c.execute(text("CREATE TEMP TABLE _la ON COMMIT DROP AS SELECT a.asset_id, l.* FROM _l l JOIN asset a USING (seed_key)"))
        r = c.execute(text(
            "INSERT INTO asset_source_link (asset_id, source_record_id, match_method, match_score, iou, decision, "
            "  decided_by, decided_at, match_detail) "
            "SELECT asset_id, source_record_id, match_method, match_score, iou, decision, "
            "  CASE WHEN decision='PROPOSED' THEN NULL ELSE :actor END, CASE WHEN decision='PROPOSED' THEN NULL ELSE now() END, "
            "  match_detail FROM _la "
            "ON CONFLICT (asset_id, source_record_id) DO UPDATE SET match_method=EXCLUDED.match_method, "
            "  match_score=EXCLUDED.match_score, iou=EXCLUDED.iou, decision=EXCLUDED.decision, "
            "  decided_by=EXCLUDED.decided_by, decided_at=EXCLUDED.decided_at, match_detail=EXCLUDED.match_detail "
            "WHERE (asset_source_link.decided_by IS NULL OR asset_source_link.decided_by = :actor) "
            "  AND (asset_source_link.match_method, asset_source_link.match_score, asset_source_link.iou, "
            "       asset_source_link.decision, asset_source_link.match_detail) IS DISTINCT FROM "
            "      (EXCLUDED.match_method, EXCLUDED.match_score, EXCLUDED.iou, EXCLUDED.decision, EXCLUDED.match_detail)"),
            {"actor": C.ACTOR})
        st["links_written"] = r.rowcount
        r = c.execute(text(
            "DELETE FROM asset_source_link l USING asset a WHERE l.asset_id=a.asset_id AND a.seed_key = ANY(:k) "
            "AND (l.decided_by IS NULL OR l.decided_by = :actor) "
            "AND NOT EXISTS (SELECT 1 FROM _la x WHERE x.asset_id=l.asset_id AND x.source_record_id=l.source_record_id)"),
            {"k": [a.seed_key for a in assets], "actor": C.ACTOR})
        st["stale_links_deleted"] = r.rowcount

        # identifiers (ACCEPTED links only)
        c.execute(text("CREATE TEMP TABLE _i (seed_key text, scheme text, value text, source_record_id bigint) ON COMMIT DROP"))
        with cur.copy("COPY _i FROM STDIN") as cp:
            for row in _identifiers(links):
                cp.write_row(row)
        r = c.execute(text(
            "INSERT INTO asset_identifier (asset_id, scheme, value, source_record_id) "
            "SELECT DISTINCT ON (a.asset_id, i.scheme, i.value) a.asset_id, i.scheme, i.value, i.source_record_id "
            "FROM _i i JOIN asset a USING (seed_key) ORDER BY a.asset_id, i.scheme, i.value, i.source_record_id "
            "ON CONFLICT DO NOTHING"))
        st["identifiers_inserted"] = r.rowcount
        r = c.execute(text(
            "DELETE FROM asset_identifier x USING asset a WHERE x.asset_id=a.asset_id AND a.seed_key = ANY(:k) "
            "AND x.source_record_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM _i i JOIN asset b USING (seed_key) "
            "WHERE b.asset_id=x.asset_id AND i.scheme=x.scheme AND i.value=x.value)"), {"k": [a.seed_key for a in assets]})
        st["stale_identifiers_deleted"] = r.rowcount
    return st


def summarise(assets: list[Asset], links: list[Link]) -> dict:
    dec = defaultdict(Counter)
    for l in links:
        if l.method != "seed":
            dec[l.source_id][l.decision] += 1
    return {
        "assets_per_cell": dict(sorted(Counter(a.cell_id or "none" for a in assets).items())),
        "assets_per_seed_source": dict(Counter(a.seed_source for a in assets)),
        "decisions_by_source": {k: dict(v) for k, v in sorted(dec.items())},
        "proposed_needing_review": sum(1 for l in links if l.decision == "PROPOSED"),
        "assets_with_proposed": len({l.seed_key for l in links if l.decision == "PROPOSED"}),
    }


def run(scope: str = "pilot", dry_run: bool = False) -> dict:
    if scope not in ("pilot", "state"):
        raise ValueError("scope must be pilot|state")
    run_id = None if dry_run else start_run("REGISTRY_RECONCILE", {"scope": scope,
                                            "thresholds": {"accept": S.ACCEPT, "reject": S.REJECT},
                                            "weights": {"iou": S.W_IOU, "cont": S.W_CONT, "name": S.W_NAME,
                                                        "village": S.W_VILLAGE, "iou_ref": S.IOU_REF}})
    t0 = time.time()
    try:
        assets, links, stats = build(scope)
        stats.update(summarise(assets, links))
        if not dry_run:
            stats["write"] = write(assets, links, scope)
        stats["seconds"] = round(time.time() - t0, 1)
        if run_id:
            finish_run(run_id, "OK", stats)
        return stats
    except Exception as e:
        if run_id:
            finish_run(run_id, "FAILED", {"error": repr(e)})
        raise


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scope", choices=["pilot", "state"], default="pilot")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(json.dumps(run(a.scope, a.dry_run), indent=1, default=str))


if __name__ == "__main__":
    main()
