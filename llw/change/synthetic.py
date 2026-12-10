"""Synthetic ARD scenarios for testing the change engine end-to-end without real imagery.

A small cell on the real grid CRS with two tanks:

* **Lake A** (seasonal): full water Aug–Jan, drawdown to a small pool Apr–Jun every year (exposed dark bed).
  Expected: no alert (seasonal drawdown within the envelope).
* **Lake B** (perennial) with scripted events from `events` (permanent fill growing over time, a sub-MMU
  patch, a built patch in the buffer, a built patch on the boundary, a one-date bright artefact).

Monsoon months (Jul–Sep) are fully clouded in S2 (SCL=9) as measured in docs/02 §2.6; S1 (if enabled)
still sees water. Reflectances are representative values (×10000) per class with Gaussian noise.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from shapely.geometry import Point

from llw.change.io import AssetInfo
from llw.grid import Cell

#            B02   B03   B04   B05   B06   B07   B08   B8A   B11   B12
SIG = {
    "W":    [600, 800, 600, 500, 400, 350, 300, 280, 150, 100],
    "V":    [400, 700, 400, 1200, 2800, 3200, 3500, 3600, 2000, 1000],
    "S":    [900, 1200, 1500, 1700, 1900, 2000, 2100, 2200, 2300, 2000],
    "FILL": [1500, 1900, 2400, 2600, 2800, 2900, 3000, 3100, 3800, 3300],
    "I":    [1300, 1400, 1500, 1550, 1600, 1650, 1700, 1750, 1850, 1700],
}
SCL = {"W": 6, "V": 4, "S": 5, "FILL": 5, "I": 5}
S1SIG = {"W": (-22.0, -28.0), "V": (-9.0, -16.0), "S": (-12.0, -22.0), "FILL": (-10.0, -21.0), "I": (-5.0, -14.0)}


@dataclass
class Event:
    kind: str                      # 'FILL' | 'I'  (target surface)
    rows: tuple[int, int]
    cols: tuple[int, int]
    start: date
    end: date | None = None        # None = permanent
    only_dates: tuple = ()         # if set: only on these exact dates (artefacts)


@dataclass
class Scenario:
    H: int = 60
    W: int = 120
    s2_step_days: int = 10
    s1_step_days: int = 12
    start: date = date(2019, 1, 3)
    end: date = date(2025, 6, 30)
    with_s1: bool = True
    cloudy_months: tuple = (7, 8, 9)
    noise: float = 60.0
    events: list[Event] = field(default_factory=list)
    drought_years: tuple = ()      # years in which lake A dries completely Mar–Jun
    cloud_dates: tuple = ()        # extra fully-clouded S2 dates
    seed: int = 7

    def cell(self) -> Cell:
        x0, y0 = 500000.0, 1900000.0
        return Cell("T01", "synthetic", "test", (0, 0, 0, 0), "EPSG:32644",
                    Affine(10, 0, x0, 0, -10, y0), self.W, self.H)

    def s2_dates(self) -> list[date]:
        out, d = [], self.start
        while d <= self.end:
            out.append(d)
            d += timedelta(days=self.s2_step_days)
        return out

    def s1_dates(self) -> list[date]:
        if not self.with_s1:
            return []
        out, d = [], self.start + timedelta(days=4)
        while d <= self.end:
            out.append(d)
            d += timedelta(days=self.s1_step_days)
        return out


LAKE_A = (30, 30, 12)     # row, col, radius(px) of governing circle
LAKE_B = (30, 90, 12)


def _px_center(cell: Cell, r: float, c: float) -> tuple[float, float]:
    return cell.transform @ (c + 0.5, r + 0.5)


def assets(sc: Scenario) -> list[AssetInfo]:
    cell = sc.cell()
    out = []
    for i, (r, c, rad) in enumerate((LAKE_A, LAKE_B)):
        x, y = _px_center(cell, r - 0.5, c - 0.5)
        gov = Point(x, y).buffer(rad * 10.0, quad_segs=32)
        out.append(AssetInfo(asset_id=f"00000000-0000-0000-0000-00000000000{i + 1}", asset_code=f"TG-T01-000{i + 1}",
                             cell_id="T01", governing=gov, buffer=gov.buffer(30.0), governing_boundary_id=None,
                             governing_btype="MAPPED", buffer_btype="BUFFER_DERIVED", priority=2))
    return out


def _disk(H, W, r, c, rad) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    return (yy - r + 0.5) ** 2 + (xx - c + 0.5) ** 2 <= rad ** 2


def class_map(sc: Scenario, d: date) -> np.ndarray:
    """Surface class names (object array) for date d (before clouds)."""
    H, W = sc.H, sc.W
    m = np.full((H, W), "V", dtype=object)
    # lake A: seasonal
    ra, ca, rad = LAKE_A
    m[_disk(H, W, ra, ca, rad)] = "S"
    wr = rad if d.month in (8, 9, 10, 11, 12, 1) else (9 if d.month in (2, 3, 7) else 6)
    if d.year in sc.drought_years and d.month in (3, 4, 5, 6):
        wr = 0
    if wr:
        m[_disk(H, W, ra, ca, wr)] = "W"
    # lake B: perennial water radius 10 inside governing 12, dry fringe
    rb, cb, radb = LAKE_B
    m[_disk(H, W, rb, cb, radb)] = "S"
    m[_disk(H, W, rb, cb, 10)] = "W"
    for e in sc.events:
        on = (d in e.only_dates) if e.only_dates else (d >= e.start and (e.end is None or d <= e.end))
        if on:
            m[e.rows[0]:e.rows[1], e.cols[0]:e.cols[1]] = e.kind
    return m


def write_ard(sc: Scenario, data_dir: Path) -> tuple[Cell, list[AssetInfo]]:
    cell = sc.cell()
    rng = np.random.default_rng(sc.seed)
    prof = dict(driver="GTiff", width=sc.W, height=sc.H, crs=cell.crs, transform=cell.transform,
                tiled=False, compress="deflate")
    s2dir = data_dir / "ard" / cell.cell_id / "s2"
    s2dir.mkdir(parents=True, exist_ok=True)
    names = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL"]
    for d in sc.s2_dates():
        m = class_map(sc, d)
        arr = np.zeros((11, sc.H, sc.W), np.float32)
        for k, sig in SIG.items():
            sel = m == k
            arr[:10, sel] = np.array(sig, np.float32)[:, None]
            arr[10, sel] = SCL[k]
        arr[:10] += rng.normal(0, sc.noise, arr[:10].shape)
        if d.month in sc.cloudy_months or d in sc.cloud_dates:
            arr[10] = 9
        a16 = np.clip(arr, 1, 65000).astype(np.uint16)
        with rasterio.open(s2dir / f"{d.isoformat()}.tif", "w", count=11, dtype="uint16", nodata=0, **prof) as dst:
            dst.write(a16)
            for i, n in enumerate(names):
                dst.set_band_description(i + 1, n)
    if sc.with_s1:
        s1dir = data_dir / "ard" / cell.cell_id / "s1"
        s1dir.mkdir(parents=True, exist_ok=True)
        for d in sc.s1_dates():
            m = class_map(sc, d)
            arr = np.zeros((2, sc.H, sc.W), np.float32)
            for k, (vv, vh) in S1SIG.items():
                sel = m == k
                arr[0, sel], arr[1, sel] = vv, vh
            arr += rng.normal(0, 1.0, arr.shape).astype(np.float32)
            with rasterio.open(s1dir / f"{d.isoformat()}.tif", "w", count=2, dtype="float32", nodata=np.nan,
                               **prof) as dst:
                dst.write(arr)
                dst.set_band_description(1, "VV")
                dst.set_band_description(2, "VH")
    return cell, assets(sc)


def nov23_dates(sc: Scenario) -> list[date]:
    return [d for d in sc.s2_dates() if d.year == 2023 and d.month == 11]


def default_scenario(**kw) -> Scenario:
    sc = Scenario(**kw)
    nov = nov23_dates(sc)
    sc.events = default_events(nov[-1])
    sc.cloud_dates = tuple(nov[:-1])          # artefact is the month's only clear view → NEW, then reverts
    return sc


def default_events(artefact_date: date) -> list[Event]:
    """Events used by the tests. Lake B: centre (row 30, col 90), governing radius 12 px → pixel rows 18..41;
    derived buffer 30 m → rows 42..44 at the bottom; ±1 px uncertainty band → rows 17/18 top, 41/42 bottom."""
    return [
        # permanent earth fill inside lake B water, appearing Feb 2024, growing in Apr 2024
        Event("FILL", (24, 29), (84, 89), date(2024, 2, 1)),
        Event("FILL", (24, 29), (89, 92), date(2024, 4, 1)),
        # sub-MMU fill (2x2 = 4 px < 5 px MMU)
        Event("FILL", (34, 36), (94, 96), date(2024, 2, 1)),
        # built patch in lake B's buffer ring (rows 43..44, outside the band) → INSIDE_BUFFER
        Event("I", (43, 45), (88, 91), date(2024, 5, 1)),
        # built patch straddling lake B's top edge (rows 17..18 = band) → BOUNDARY_UNCERTAIN
        Event("I", (17, 19), (89, 92), date(2024, 5, 1)),
        # one-date bright artefact inside lake A water → NEW then TRANSIENT
        Event("FILL", (27, 32), (27, 32), artefact_date, only_dates=(artefact_date,)),
    ]
