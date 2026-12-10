"""Fixed processing grid.

Every raster in the system (S2, S1, model outputs, change masks) for a processing
cell is written on the SAME pixel grid: CRS = settings.grid_crs, resolution =
settings.grid_res_m, origin snapped to multiples of the resolution. This removes
resampling drift between dates — the precondition for pixel-wise change detection.

Processing cell = a rectangle of the grid (pilot: config/pilot_aois.geojson;
statewide: a tiling of the state, e.g. 10 km x 10 km).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from affine import Affine
from pyproj import Transformer
from shapely.geometry import box, shape
from shapely.ops import transform as shp_transform

from llw.config import settings


@dataclass(frozen=True)
class Cell:
    cell_id: str
    name: str
    stratum: str
    bbox_wgs84: tuple[float, float, float, float]   # lon_min, lat_min, lon_max, lat_max
    crs: str
    transform: Affine
    width: int
    height: int

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Bounds in grid CRS (left, bottom, right, top)."""
        t = self.transform
        return (t.c, t.f + t.e * self.height, t.c + t.a * self.width, t.f)

    def geometry_wgs84(self):
        return box(*self.bbox_wgs84)


def snap_cell(cell_id: str, name: str, stratum: str, bbox_wgs84, crs: str | None = None,
              res: float | None = None) -> Cell:
    s = settings()
    crs = crs or s.grid_crs
    res = res or s.grid_res_m
    tf = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    g = shp_transform(tf.transform, box(*bbox_wgs84))
    minx, miny, maxx, maxy = g.bounds
    minx = math.floor(minx / res) * res
    miny = math.floor(miny / res) * res
    maxx = math.ceil(maxx / res) * res
    maxy = math.ceil(maxy / res) * res
    width = int(round((maxx - minx) / res))
    height = int(round((maxy - miny) / res))
    return Cell(cell_id, name, stratum, tuple(bbox_wgs84), crs,
                Affine(res, 0, minx, 0, -res, maxy), width, height)


def load_pilot_cells(path=None) -> list[Cell]:
    path = path or settings().pilot_aois
    fc = json.loads(open(path).read())
    cells = []
    for f in fc["features"]:
        p = f["properties"]
        cells.append(snap_cell(p["cell_id"], p["name"], p["stratum"], shape(f["geometry"]).bounds))
    return cells
