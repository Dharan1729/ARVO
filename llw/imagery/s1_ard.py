"""Sentinel-1 RTC analysis-ready data per (cell, date) — CONTRACTS §4.

Source: Microsoft Planetary Computer `sentinel-1-rtc` (IW GRD, radiometrically terrain corrected
gamma0, linear power, float32 COGs in UTM at 10 m, nodata -32768). Asset URLs need a SAS token;
`planetary_computer.sign()` is called right before each read (tokens are cached and refreshed by the
library, so multi-hour runs do not fail on expiry).

Per (cell, date): VV and VH of each slice are warped onto the cell grid (bilinear; PC RTC in
EPSG:32644 is on a 10 m grid aligned to ours, so this is an identity copy for our cells),
converted to dB = 10*log10(gamma0), mosaicked (first finite pixel, slices in id order) and written
as float32 COG with NaN nodata. Non-positive linear values (radar shadow / no return) -> NaN; the
count is tagged. valid_fraction = fraction of pixels finite in both VV and VH.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from rasterio.enums import Resampling

from llw.grid import Cell
from llw.imagery.common import ard_dir, sha256_file
from llw.imagery.s2_ard import read_on_grid, write_cog
from llw.imagery.stac import Scene

log = logging.getLogger("llw.imagery.s1")

BANDS = ["VV", "VH"]
PC_NODATA = -32768.0


def sign(href: str) -> str:
    import planetary_computer
    return planetary_computer.sign(href.split("?")[0])


def to_db(lin: np.ndarray, nodata: float = PC_NODATA) -> tuple[np.ndarray, int]:
    """Linear gamma0 -> dB float32; nodata / non-finite / <= 0 -> NaN. Returns (dB, n_nonpositive)."""
    lin = lin.astype(np.float32, copy=False)
    data = np.isfinite(lin) & (lin != nodata)
    pos = data & (lin > 0)
    out = np.full(lin.shape, np.nan, dtype=np.float32)
    out[pos] = 10.0 * np.log10(lin[pos])
    return out, int(np.count_nonzero(data & ~pos))


def mosaic_first_finite(stacks: list[np.ndarray]) -> np.ndarray:
    """(bands,H,W) stacks -> first finite value per pixel *per band group* (a pixel is taken from the
    first slice where all bands are finite, else first slice where any band is finite)."""
    out = np.full(stacks[0].shape, np.nan, dtype=np.float32)
    filled = np.zeros(stacks[0].shape[1:], dtype=bool)
    for allf in (True, False):
        for s in stacks:
            ok = np.all(np.isfinite(s), axis=0) if allf else np.any(np.isfinite(s), axis=0)
            sel = ok & ~filled
            out[:, sel] = s[:, sel]
            filled |= sel
    return out


@dataclass
class S1Result:
    cell_id: str
    obs_date: str
    status: str
    collection: str
    acquisition_ids: list[str]
    valid_fraction: float = 0.0
    path: Path | None = None
    sha256: str | None = None
    bytes_written: int = 0
    seconds: float = 0.0
    error: str | None = None


def build_s1_ard(cell: Cell, scene: Scene, out_dir: Path | None = None) -> S1Result:
    t0 = time.time()
    res = S1Result(cell.cell_id, scene.obs_date.isoformat(), "failed", scene.collection, scene.acquisition_ids)
    try:
        stacks, nonpos = [], 0
        for it in scene.items:
            bands = []
            for b in ("vv", "vh"):
                lin = read_on_grid(sign(it.assets[b].href), cell, Resampling.bilinear, src_nodata=PC_NODATA,
                                   dtype="float32")
                db, n = to_db(lin)
                nonpos += n
                bands.append(db)
            stacks.append(np.stack(bands))
        data = mosaic_first_finite(stacks)
        valid = np.all(np.isfinite(data), axis=0)
        res.valid_fraction = float(valid.mean())
        if res.valid_fraction == 0.0:
            res.status = "skipped"
            return res
        p0 = scene.items[0].properties
        tags = {
            "acquisition_ids": ",".join(scene.acquisition_ids),
            "stac_collection": scene.collection,
            "sensor": "Sentinel-1 C-SAR IW GRD -> RTC gamma0 (Planetary Computer)",
            "platforms": ",".join(sorted({str(i.properties.get("platform")) for i in scene.items})),
            "orbit_state": ",".join(sorted({str(i.properties.get("sat:orbit_state")) for i in scene.items})),
            "relative_orbit": ",".join(sorted({str(i.properties.get("sat:relative_orbit")) for i in scene.items})),
            "absolute_orbit": ",".join(sorted({str(i.properties.get("sat:absolute_orbit")) for i in scene.items})),
            "orbit_source": str(p0.get("s1:orbit_source")),
            "product_timeliness": str(p0.get("s1:product_timeliness")),
            "start_datetime": str(p0.get("start_datetime")),
            "obs_date": res.obs_date,
            "units": "dB = 10*log10(linear gamma0 RTC)",
            "nonpositive_linear_to_nan": str(nonpos),
            "valid_fraction": f"{res.valid_fraction:.5f}",
            "resampling": "bilinear (identity on aligned grids)",
            "cell_id": cell.cell_id,
        }
        out_dir = out_dir or ard_dir(cell.cell_id, "s1")
        path = out_dir / f"{res.obs_date}.tif"
        write_cog(path, data.astype(np.float32), cell, BANDS, nodata=float("nan"), tags=tags)
        res.path, res.sha256 = path, sha256_file(path)
        res.bytes_written = path.stat().st_size
        res.status = "written"
    except Exception as e:  # noqa: BLE001
        res.error = f"{type(e).__name__}: {e}"[:500]
        log.error("S1 %s %s failed: %s", cell.cell_id, scene.obs_date, res.error)
    finally:
        res.seconds = time.time() - t0
    return res
