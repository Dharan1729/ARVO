"""STAC discovery for Sentinel-2 L2A (Earth Search) and Sentinel-1 RTC (Planetary Computer).

Outputs `Scene` objects: one per (cell, acquisition date) holding every STAC item (MGRS granule
or S1 slice) of that date that intersects the cell. Every discovered item is recorded in the
`acquisition` table (imagery component owns it; CONTRACTS §5).

Sentinel-2 collection strategy
------------------------------
Primary: Earth Search `sentinel-2-c1-l2a` (ESA Collection-1 reprocessing, baseline >= 05.00 for the
whole archive -> radiometrically consistent). That mirror is incomplete (measured over pilot
cells: 2022 has ~6 dates vs ~72 expected; 2017-2019 partial). Fallback: Earth Search
`sentinel-2-l2a` (original processing, mixed baselines). The gap is detected automatically: for each
calendar year the number of distinct acquisition dates in primary is compared with fallback; a year
whose primary count is < `gap_ratio` x fallback count is a *gap year*, and fallback dates missing
from primary are added for that year. Every scene records which collection it came from.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

import pystac
import pystac_client
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from sqlalchemy import text

from llw.config import settings
from llw.grid import Cell
from llw.imagery.common import retry

log = logging.getLogger("llw.imagery.stac")

S2_FALLBACK_COLLECTION = "sentinel-2-l2a"
LICENCE = "Copernicus open"   # Copernicus Sentinel data terms (free, full and open)


@dataclass
class Scene:
    """All STAC items of one sensor pass (one UTC date) intersecting a cell."""
    cell_id: str
    obs_date: date
    sensor: str                       # 's2' | 's1'
    collection: str                   # STAC collection the items come from
    items: list[pystac.Item] = field(default_factory=list)

    @property
    def acquisition_ids(self) -> list[str]:
        return sorted(i.id for i in self.items)


def _baseline_key(b: str | None) -> tuple[int, int]:
    try:
        major, minor = (b or "0.0").split(".")
        return int(major), int(minor)
    except ValueError:
        return (0, 0)


@retry(tries=6, base=2.0)
def _search_once(url: str, collection: str, bbox, dt: str, signed: bool) -> list[pystac.Item]:
    if signed:
        import planetary_computer
        client = pystac_client.Client.open(url, modifier=planetary_computer.sign_inplace)
    else:
        client = pystac_client.Client.open(url)
    # Earth Search returns HTTP 500 on large pages; 100 is reliable.
    return list(client.search(collections=[collection], bbox=bbox, datetime=dt, limit=100).items())


def search_items(url: str, collection: str, bbox: tuple[float, float, float, float],
                 start: date, end: date, signed: bool = False) -> list[pystac.Item]:
    """Search one collection, chunked per calendar year (cheap retries, bounded pages)."""
    out: list[pystac.Item] = []
    for y in range(start.year, end.year + 1):
        s = max(start, date(y, 1, 1))
        e = min(end, date(y, 12, 31))
        out += _search_once(url, collection, bbox, f"{s.isoformat()}T00:00:00Z/{e.isoformat()}T23:59:59Z", signed)
    # de-duplicate by id (year chunk edges)
    return list({i.id: i for i in out}.values())


def _group_s2(cell: Cell, items: Iterable[pystac.Item], collection: str) -> dict[date, Scene]:
    """Group by UTC date; within a date keep one item per MGRS tile (highest processing baseline)."""
    by_date_tile: dict[tuple[date, str], pystac.Item] = {}
    for it in items:
        d = it.datetime.date()
        tile = it.properties.get("grid:code") or it.properties.get("s2:mgrs_tile") or it.id
        k = (d, tile)
        cur = by_date_tile.get(k)
        if cur is None or _baseline_key(it.properties.get("s2:processing_baseline")) > \
                _baseline_key(cur.properties.get("s2:processing_baseline")):
            by_date_tile[k] = it
    scenes: dict[date, Scene] = {}
    for (d, _), it in sorted(by_date_tile.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        scenes.setdefault(d, Scene(cell.cell_id, d, "s2", collection)).items.append(it)
    return scenes


def search_s2(cell: Cell, start: date, end: date, gap_ratio: float = 0.9,
              primary: str | None = None, fallback: str = S2_FALLBACK_COLLECTION
              ) -> tuple[list[Scene], dict[int, dict[str, Any]]]:
    """Discover S2 L2A scenes for a cell; returns (scenes sorted by date, per-year gap report)."""
    s = settings()
    primary = primary or s.stac_s2_collection
    bbox = cell.bbox_wgs84
    p_scenes = _group_s2(cell, search_items(s.stac_s2_url, primary, bbox, start, end), primary)
    f_scenes = _group_s2(cell, search_items(s.stac_s2_url, fallback, bbox, start, end), fallback)
    report: dict[int, dict[str, Any]] = {}
    scenes = dict(p_scenes)
    for y in range(start.year, end.year + 1):
        np_ = sum(1 for d in p_scenes if d.year == y)
        nf = sum(1 for d in f_scenes if d.year == y)
        gap = nf > 0 and np_ < gap_ratio * nf
        filled = 0
        if gap:
            for d, sc in f_scenes.items():
                if d.year == y and d not in scenes:
                    scenes[d] = sc
                    filled += 1
        report[y] = {"primary_dates": np_, "fallback_dates": nf, "gap": gap, "filled_from_fallback": filled}
        if gap:
            log.info("%s %d: %s has %d dates vs %s %d -> gap year, %d dates filled from fallback",
                     cell.cell_id, y, primary, np_, fallback, nf, filled)
    return [scenes[d] for d in sorted(scenes)], report


def search_s1(cell: Cell, start: date, end: date) -> list[Scene]:
    """Discover S1 RTC scenes (Planetary Computer). Groups slices by (UTC date, orbit direction);
    if two directions fall on the same date (rare) the one with more slices/coverage is kept and
    the other is logged (one ARD per cell-date by contract)."""
    s = settings()
    items = search_items(s.stac_s1_url, s.stac_s1_collection, cell.bbox_wgs84, start, end, signed=True)
    groups: dict[tuple[date, str], list[pystac.Item]] = defaultdict(list)
    for it in items:
        groups[(it.datetime.date(), it.properties.get("sat:orbit_state", "?"))].append(it)
    cell_geom = cell.geometry_wgs84()
    by_date: dict[date, Scene] = {}
    for (d, orbit), its in sorted(groups.items()):
        cov = sum(shape(i.geometry).intersection(cell_geom).area for i in its)
        cur = by_date.get(d)
        if cur is not None:
            cur_cov = sum(shape(i.geometry).intersection(cell_geom).area for i in cur.items)
            log.warning("%s %s: two S1 orbit directions on one date; keeping the larger coverage", cell.cell_id, d)
            if cov <= cur_cov:
                continue
        by_date[d] = Scene(cell.cell_id, d, "s1", s.stac_s1_collection, sorted(its, key=lambda i: i.id))
    return [by_date[d] for d in sorted(by_date)]


# ---------------------------------------------------------------------------------- acquisition rows

def _multipolygon_geojson(geom: dict) -> str:
    g = shape(geom)
    if isinstance(g, Polygon):
        g = MultiPolygon([g])
    return json.dumps(mapping(g))


def _self_href(it: pystac.Item) -> str | None:
    href = it.get_self_href()
    if href:
        return href.split("?")[0]
    for link in it.links:
        if link.rel == "self":
            return str(link.href).split("?")[0]
    return None


def acquisition_row(it: pystac.Item, collection: str) -> dict[str, Any]:
    p = it.properties
    if collection.startswith("sentinel-1"):
        sensor = "SAR-C"
        baseline = "/".join(str(p[k]) for k in ("s1:product_timeliness", "s1:orbit_source") if p.get(k)) or None
        gsd = p.get("gsd") or p.get("sar:pixel_spacing_range") or 10
    else:
        sensor = "MSI"
        baseline = p.get("s2:processing_baseline")
        gsd = p.get("gsd") or 10
    return {"id": it.id, "coll": collection, "sensor": sensor, "platform": p.get("platform"),
            "dt": it.datetime.isoformat() if isinstance(it.datetime, datetime) else str(it.datetime),
            "gsd": gsd, "pb": baseline, "cc": p.get("eo:cloud_cover"),
            "fp": _multipolygon_geojson(it.geometry), "href": _self_href(it), "lic": LICENCE}


def record_acquisitions(scenes: Iterable[Scene]) -> int:
    """Upsert every STAC item of the scenes into `acquisition`. Returns rows written."""
    from llw.db import tx
    rows = {}
    for sc in scenes:
        for it in sc.items:
            rows[it.id] = acquisition_row(it, sc.collection)
    if not rows:
        return 0
    sql = text(
        "INSERT INTO acquisition(acquisition_id, collection, sensor, platform, acquired_at, gsd_m, "
        "processing_baseline, scene_cloud_pct, footprint, stac_href, licence) VALUES "
        "(:id, :coll, :sensor, :platform, CAST(:dt AS timestamptz), :gsd, :pb, :cc, "
        "ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(:fp), 4326)), :href, :lic) "
        "ON CONFLICT (acquisition_id) DO UPDATE SET collection=EXCLUDED.collection, sensor=EXCLUDED.sensor, "
        "platform=EXCLUDED.platform, acquired_at=EXCLUDED.acquired_at, gsd_m=EXCLUDED.gsd_m, "
        "processing_baseline=EXCLUDED.processing_baseline, scene_cloud_pct=EXCLUDED.scene_cloud_pct, "
        "footprint=EXCLUDED.footprint, stac_href=EXCLUDED.stac_href, licence=EXCLUDED.licence")
    with tx() as c:
        c.execute(sql, list(rows.values()))
    return len(rows)
