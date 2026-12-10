"""Download selected TGRAC layers to GeoPackage by paging over object IDs.

The server (ArcGIS 10.22) has maxRecordCount=1000, no pagination support and no
f=geojson, so we: (1) fetch all object IDs, (2) request chunks with a
`OID >= a AND OID <= b` where-clause, (3) convert Esri JSON geometries ourselves.
Geometries are stored *as served* (no repair) so the quality report can measure
validity honestly.

Usage:  .venv/bin/python -I research/arcgis_download.py [key ...]
Output: research/outputs/raw/<key>.gpkg
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import geopandas as gpd  # noqa: E402
from shapely.geometry import LineString, MultiLineString, MultiPoint, Point, Polygon  # noqa: E402
from shapely.geometry import MultiPolygon  # noqa: E402

from common import RAW, SERVICES, get_json  # noqa: E402

# key -> (service, layer id)
TARGETS = {
    "tis_25_geotagged_wb": ("TIS", 25),
    "tis_28_wb_soi_sat_revenue": ("TIS", 28),
    "tis_29_wb_status": ("TIS", 29),
    "tis_30_wb_disappeared": ("TIS", 30),
    "tis_31_wb_sat_2022": ("TIS", 31),
    "tis_32_soi_wb": ("TIS", 32),
    "tis_34_wb_tank": ("TIS", 34),
    "tis_35_reservoirs": ("TIS", 35),
    "tis_05_district": ("TIS", 5),
    "tis_08_mandal": ("TIS", 8),
    "tis_10_village": ("TIS", 10),
    "tis_27_hmda_orr_ghmc": ("TIS", 27),
    "tisq_05_ts_wb_final2": ("TIS_Query", 5),
    "base_14_lakes_ponds_tanks": ("BaseLayers", 14),
    "base_16_reservoirs": ("BaseLayers", 16),
}
CHUNK = 500


def _signed_area(ring):
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1]))


def esri_to_shapely(g: dict | None, gtype: str):
    if not g:
        return None
    if gtype == "esriGeometryPoint":
        return Point(g["x"], g["y"]) if g.get("x") is not None else None
    if gtype == "esriGeometryMultipoint":
        return MultiPoint([tuple(p[:2]) for p in g.get("points", [])])
    if gtype == "esriGeometryPolyline":
        paths = [LineString([tuple(p[:2]) for p in path]) for path in g.get("paths", []) if len(path) > 1]
        return MultiLineString(paths) if paths else None
    if gtype == "esriGeometryPolygon":
        rings = [[tuple(p[:2]) for p in r] for r in g.get("rings", []) if len(r) >= 4]
        if not rings:
            return None
        # Esri: outer rings clockwise (negative signed area), holes counter-clockwise.
        outers = [r for r in rings if _signed_area(r) < 0] or [rings[0]]
        holes = [r for r in rings if r not in outers]
        polys = []
        for o in outers:
            op = Polygon(o)
            mine = [h for h in holes if op.buffer(0).contains(Point(h[0]))]
            polys.append(Polygon(o, mine))
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    raise ValueError(gtype)


def download(key: str) -> None:
    svc, lid = TARGETS[key]
    base = f"{SERVICES[svc]}/{lid}"
    out = RAW / f"{key}.gpkg"
    if out.exists():
        print(f"skip {key} (exists)")
        return
    meta = get_json(base)
    gtype = meta["geometryType"]
    oid_field = next(f["name"] for f in meta["fields"] if f["type"] == "esriFieldTypeOID")
    ids = sorted(get_json(f"{base}/query", {"where": "1=1", "returnIdsOnly": "true"})["objectIds"] or [])
    expected = get_json(f"{base}/query", {"where": "1=1", "returnCountOnly": "true"})["count"]
    rows, geoms = [], []
    for i in range(0, len(ids), CHUNK):
        a, b = ids[i], ids[min(i + CHUNK, len(ids)) - 1]
        data = get_json(
            f"{base}/query",
            {
                "where": f"{oid_field} >= {a} AND {oid_field} <= {b}",
                "outFields": "*",
                "returnGeometry": "true",
                "outSR": "4326",
            },
        )
        if "error" in data:
            raise RuntimeError(f"{key} chunk {a}-{b}: {data['error']}")
        feats = data.get("features", [])
        if data.get("exceededTransferLimit"):
            raise RuntimeError(f"{key} chunk {a}-{b} exceeded transfer limit; reduce CHUNK")
        for f in feats:
            rows.append(f["attributes"])
            geoms.append(esri_to_shapely(f.get("geometry"), gtype))
        print(f"  {key}: {len(rows)}/{expected}", end="\r")
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    gdf = gdf.drop(columns=[c for c in gdf.columns if c.lower() in ("shape",)], errors="ignore")
    gdf.to_file(out, driver="GPKG", layer=key)
    status = "OK" if len(gdf) == expected else "MISMATCH"
    print(f"{key}: downloaded {len(gdf)} / server count {expected} -> {status}")


def main(keys: list[str]) -> None:
    for k in keys or TARGETS:
        download(k)


if __name__ == "__main__":
    main(sys.argv[1:])
