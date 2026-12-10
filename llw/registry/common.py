"""Shared helpers for the registry component: source ids, geometry hygiene, DB I/O."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
from sqlalchemy import text
from sqlalchemy.engine import Connection

from llw.config import REPO_ROOT, settings

log = logging.getLogger("llw.registry")

WGS84 = "EPSG:4326"
METRIC_CRS = "EPSG:32644"   # same metric CRS as the processing grid (settings().grid_crs)
ACTOR = "llw.registry"      # decided_by marker for automatic decisions (humans use their username)

# Source ids (data_source.source_id)
L29 = "TGRAC_TIS_L29"
L34 = "TGRAC_TIS_L34"
B14 = "TGIIC_BASE_L14"
SOI = "TGRAC_TIS_L32_SOI"
L31 = "TGRAC_TIS_L31_SAT2022"
VIL = "TGRAC_TIS_L10_VILLAGE"
DIS = "TGRAC_TIS_L05_DISTRICT"
L25 = "TGRAC_TIS_L25_GEOTAG"
L27 = "TGRAC_TIS_L27_HMDA_ORR_GHMC"
JD = "JAL_DHAROHAR_2018"
HMDA = "HMDA_LAKES_PORTAL"

# Identifier scheme per source (asset_identifier.scheme)
ID_SCHEME = {L29: "TGRAC_L29_FID", L34: "TGRAC_L34_OBJECTID", B14: "BASE14_OBJECTID", SOI: "SOI_FID",
             L31: "TGRAC_L31_FID", JD: "JD_UNIQUE_ID", HMDA: "HMDA_LAKE_ID"}

POLYGON_MATCH_SOURCES = (L34, B14, SOI, L31)   # matched to assets by geometry


def raw_dir() -> Path:
    return settings().sources_dir


def rel(p: Path) -> str:
    """Path relative to the repo root (stored as raw_uri so the DB is not tied to one laptop)."""
    try:
        return str(Path(p).resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(p)


def file_sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


# ----------------------------------------------------------------- geometry hygiene
def polygonal_make_valid(geoms: np.ndarray) -> tuple[np.ndarray, int, int]:
    """Repair invalid geometries with ``shapely.make_valid`` keeping polygonal parts only.

    Returns (geoms as MultiPolygon-or-None array, n_repaired, n_emptied). Valid inputs are only
    promoted to MultiPolygon (no coordinate change). Inputs that are null stay null.
    """
    geoms = np.asarray(geoms, dtype=object)
    out = geoms.copy()
    notnull = ~shapely.is_missing(geoms)
    invalid = notnull & ~shapely.is_valid(np.where(notnull, geoms, None))
    n_rep = int(invalid.sum())
    n_empty = 0
    if n_rep:
        fixed = shapely.make_valid(geoms[invalid])
        polys = np.array([_polygonal_part(g) for g in fixed], dtype=object)
        n_empty = int(sum(p is None for p in polys))
        out[invalid] = polys
    out = np.array([_to_multi(g) for g in out], dtype=object)
    return out, n_rep, n_empty


def _polygonal_part(g):
    if g is None or g.is_empty:
        return None
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    parts = [p for p in shapely.get_parts(g) if p.geom_type in ("Polygon", "MultiPolygon")]
    if not parts:
        return None
    u = shapely.union_all(parts)
    return u if not u.is_empty else None


def _to_multi(g):
    if g is None or g.is_empty:
        return None
    if g.geom_type == "Polygon":
        return shapely.MultiPolygon([g])
    if g.geom_type == "MultiPolygon":
        return g
    pg = _polygonal_part(g)
    return _to_multi(pg) if pg is not None else None


# ----------------------------------------------------------------- DB reads
def latest_snapshots(c: Connection, source_id: str) -> list[str]:
    """Current snapshot ids of a source: the most recently retrieved snapshot of each raw file
    (a source can span several files, e.g. the two Jal Dharohar KML parts)."""
    rows = c.execute(text(
        "SELECT DISTINCT ON (raw_uri) snapshot_id::text FROM source_snapshot WHERE source_id=:s "
        "ORDER BY raw_uri, retrieved_at DESC"), {"s": source_id}).scalars().all()
    return list(rows)


def read_records(c: Connection, source_id: str, area_wkt: str | None = None,
                 with_geom: bool = True, ids: list[int] | None = None) -> gpd.GeoDataFrame:
    """Source records of the latest retrieval of ``source_id`` (optionally only those intersecting
    ``area_wkt`` in EPSG:4326, or only ``ids``) as a GeoDataFrame with columns source_record_id,
    native_id, attributes (dict), geom_valid, geometry."""
    snaps = latest_snapshots(c, source_id)
    if not snaps:
        raise RuntimeError(f"no snapshot loaded for {source_id}; run the 'sources' step first")
    where = "snapshot_id = ANY(CAST(:snaps AS uuid[]))"
    params: dict = {"snaps": snaps}
    if area_wkt is not None:
        where += " AND ST_Intersects(geom, ST_GeomFromText(:a, 4326))"
        params["a"] = area_wkt
    if ids is not None:
        where += " AND source_record_id = ANY(:ids)"
        params["ids"] = list(ids)
    geom_sql = "ST_AsBinary(geom)" if with_geom else "NULL::bytea"
    rows = c.execute(text(f"SELECT source_record_id, native_id, attributes, geom_valid, {geom_sql} AS wkb "
                          f"FROM source_record WHERE {where} ORDER BY source_record_id"), params).all()
    geoms = shapely.from_wkb(np.array([bytes(r.wkb) if r.wkb is not None else None for r in rows], dtype=object))
    return gpd.GeoDataFrame({
        "source_record_id": [r.source_record_id for r in rows],
        "native_id": [r.native_id for r in rows],
        "attributes": [r.attributes for r in rows],
        "geom_valid": [r.geom_valid for r in rows],
    }, geometry=geoms, crs=WGS84)


def attr(a: dict, key: str) -> str | None:
    """Attribute value as a stripped string; whitespace-only/None → None (read-side only; the stored
    record stays verbatim)."""
    v = a.get(key) if a else None
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def native_sort_key(v: str):
    """Sort native ids numerically when they are integers (FID/OBJECTID), else lexically."""
    try:
        return (0, int(v), "")
    except (TypeError, ValueError):
        return (1, 0, str(v))
