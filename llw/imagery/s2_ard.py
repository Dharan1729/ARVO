"""Sentinel-2 L2A analysis-ready data per (cell, date) — CONTRACTS §4.

Pipeline for one Scene (all MGRS granules of one date intersecting the cell):
 1. Read SCL of every granule through a WarpedVRT onto the cell grid (nearest). Cheap (20 m band).
 2. Order granules (most clear pixels first; ties -> granule already in the cell CRS, which needs no
    resampling), and build a per-pixel source index: first granule whose SCL is *clear*, else first
    granule with data (so cloudy pixels still carry their SCL class).
 3. Cell valid fraction from SCL. If < `MIN_VALID` (0.05) the reflectance bands are NOT read; the
    (cell, date) is logged to `_skipped.parquet` so a "no observation" date stays explicit.
 4. Otherwise read the 10 reflectance bands of each contributing granule (WarpedVRT, bilinear; on
    exactly-aligned grids bilinear is an identity copy), **harmonise** each granule to
    reflectance x 10000 (see `boa_offset`), mosaic via the source index, write a COG.

Harmonisation (evidence in llw/imagery/README.md): from processing baseline 04.00 (2022-01-25) ESA L2A
DN carry BOA_ADD_OFFSET = -1000, i.e. reflectance = (DN - 1000) / 10000. Earth Search
`sentinel-2-c1-l2a` is reprocessed at baseline >= 05.00 for the whole archive and keeps the raw DN
(+1000) in every item. Earth Search `sentinel-2-l2a` (original processing) removed the offset from
its COGs when `earthsearch:boa_offset_applied` is true (its `raster:bands.offset = -0.1` metadata is then
stale). After subtraction, non-positive reflectance of an otherwise valid pixel is clipped to 1
(0.0001) so 0 keeps meaning nodata; clipped pixel counts are tagged.
`sentinel-2-l2a` items at baseline >= 04.00 *without* `earthsearch:boa_offset_applied=true` are ambiguous
(both states observed), so the data decide. A per-granule empirical detector (5th percentile of the
per-pixel minimum over bands on clear pixels) decides ambiguous granules; for definitive rules it is
only a QA cross-check (disagreements are tagged/counted, never applied: partly cloudy scenes with
SCL-missed shadows fool it). An ambiguous granule the detector cannot decide is excluded from the
mosaic (never guessed).
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pystac
import rasterio
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.shutil import copy as rio_copy
from rasterio.vrt import WarpedVRT

from llw.grid import Cell
from llw.imagery.common import ard_dir, retry, rel_uri, sha256_file
from llw.imagery.stac import Scene

log = logging.getLogger("llw.imagery.s2")

BANDS = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL"]
REFL_BANDS = BANDS[:-1]
ASSET_KEYS = {"B02": "blue", "B03": "green", "B04": "red", "B05": "rededge1", "B06": "rededge2",
              "B07": "rededge3", "B08": "nir", "B8A": "nir08", "B11": "swir16", "B12": "swir22", "SCL": "scl"}
BAND_RES = {"B02": 10, "B03": 10, "B04": 10, "B08": 10, "B05": 20, "B06": 20, "B07": 20, "B8A": 20,
            "B11": 20, "B12": 20, "SCL": 20}
BAD_SCL = (0, 1, 3, 8, 9, 10)   # no data, saturated/defective, cloud shadow, cloud med, cloud high, cirrus
MIN_VALID = 0.05
OFFSET = 1000
C1_COLLECTION = "sentinel-2-c1-l2a"
GUARD_MIN_PIXELS = 20000


# ------------------------------------------------------------------------------------ pure functions

def _baseline(item_props: dict) -> tuple[int, int]:
    try:
        a, b = str(item_props.get("s2:processing_baseline") or "0.0").split(".")
        return int(a), int(b)
    except ValueError:
        return (0, 0)


def boa_offset(props: dict, collection: str) -> int | None:
    """DN offset to subtract so that output = reflectance x 10000 (metadata rule; None = ambiguous).

    Evidence (llw/imagery/README.md, data/ard/_harmonisation_check.csv, 85 items, same-datatake pairs):
    - baseline < 04.00: no offset in L2A -> 0.
    - `sentinel-2-c1-l2a`: every item (baselines 05.00..05.13, 2018-2026) carries +1000 -> 1000.
    - `sentinel-2-l2a` with `earthsearch:boa_offset_applied` true: mirror removed it -> 0.
    - `sentinel-2-l2a`, baseline >= 04.00, flag false/missing: AMBIGUOUS (04.00 items with flag false were
      found both with and without the offset) -> None; the data decide (`empirical_offset`).
    - other collections: offset present unless the flag says it was applied.
    """
    if _baseline(props) < (4, 0):
        return 0
    if collection == C1_COLLECTION:
        return OFFSET
    applied = props.get("earthsearch:boa_offset_applied")
    if applied is True:
        return 0
    if collection == "sentinel-2-l2a":
        return None
    return OFFSET


def empirical_offset(refl: np.ndarray, clear: np.ndarray) -> tuple[int | None, float | None]:
    """Detect the +1000 DN offset from the data itself.

    Statistic: 5th percentile, over clear pixels, of the per-pixel minimum across reflectance bands.
    Without offset some band of nearly every surface is well below 0.1 reflectance (water NIR/SWIR,
    vegetation red/blue); with offset every DN is >= 1000 + that. Evidence (C01 clear + C02 random incl.
    cloudy scenes, 98 items of known state with >= 5 % clear pixels): with offset p5 >= 1083, without
    p5 <= 928. (p1 is NOT robust: SCL-missed shadows push it below 1000 in partly cloudy c1 scenes.)
    Decision: p5 >= 1060 -> 1000, p5 <= 960 -> 0, else inconclusive; needs >= GUARD_MIN_PIXELS clear px.
    Returns (offset | None, stat).
    """
    if clear.sum() < GUARD_MIN_PIXELS:
        return None, None
    mins = refl[:, clear].min(axis=0)
    mins = mins[mins > 0]
    if mins.size < GUARD_MIN_PIXELS:
        return None, None
    stat = float(np.percentile(mins, 5))
    if stat >= 1060:
        return OFFSET, stat
    if stat <= 960:
        return 0, stat
    return None, stat


def harmonise(dn: np.ndarray, offset: int) -> tuple[np.ndarray, int]:
    """Remove `offset` from uint16 DN; keep 0 as nodata; clip valid-but-non-positive to 1.

    Returns (harmonised uint16 array, number of clipped pixels)."""
    if offset == 0:
        return dn.astype(np.uint16, copy=False), 0
    data = dn > 0
    out = dn.astype(np.int32) - offset
    clipped = int(np.count_nonzero(data & (out < 1)))
    out = np.where(data, np.clip(out, 1, 65535), 0).astype(np.uint16)
    return out, clipped


def scl_clear(scl: np.ndarray) -> np.ndarray:
    return ~np.isin(scl, BAD_SCL)


def valid_mask(scl: np.ndarray, refl: np.ndarray) -> np.ndarray:
    """Contract valid pixel: SCL not in {0,1,3,8,9,10} and reflectance > 0 (all bands)."""
    return scl_clear(scl) & np.all(refl > 0, axis=0)


def mosaic_index(scls: list[np.ndarray]) -> np.ndarray:
    """Per-pixel source granule: first with clear SCL, else first with data (SCL != 0); 255 = none."""
    idx = np.full(scls[0].shape, 255, dtype=np.uint8)
    for i, s in enumerate(scls):          # pass 1: clear pixels
        idx[(idx == 255) & scl_clear(s)] = i
    for i, s in enumerate(scls):          # pass 2: any data (cloudy) so SCL is still informative
        idx[(idx == 255) & (s != 0)] = i
    return idx


def mosaic(stacks: dict[int, np.ndarray], idx: np.ndarray, nbands: int, dtype=np.uint16) -> np.ndarray:
    """Compose (nbands, H, W) from per-granule stacks according to the source index."""
    out = np.zeros((nbands, *idx.shape), dtype=dtype)
    for i, arr in stacks.items():
        sel = idx == i
        out[:, sel] = arr[:, sel]
    return out


# ------------------------------------------------------------------------------------ IO

@retry(tries=4, base=3.0)
def read_on_grid(href: str, cell: Cell, resampling: Resampling, src_nodata: float | None = 0,
                 dtype: str | None = None) -> np.ndarray:
    """Windowed read of one COG band reprojected onto the cell grid (exact cell transform/shape)."""
    with rasterio.open(href) as src:
        nod = src.nodata if src_nodata is None else src_nodata
        with WarpedVRT(src, crs=cell.crs, transform=cell.transform, width=cell.width, height=cell.height,
                       resampling=resampling, src_nodata=nod, nodata=nod,
                       dtype=dtype or src.dtypes[0]) as vrt:
            return vrt.read(1)


@dataclass
class S2Result:
    cell_id: str
    obs_date: str
    status: str                        # 'written' | 'skipped' | 'failed'
    collection: str
    acquisition_ids: list[str]
    valid_fraction: float = 0.0
    scl_valid_fraction: float = 0.0
    path: Path | None = None
    sha256: str | None = None
    bytes_written: int = 0
    seconds: float = 0.0
    processing_baseline: str = ""
    offset_overrides: int = 0
    clipped: int = 0
    coreg: Any = None
    error: str | None = None
    extra: dict = field(default_factory=dict)


def build_s2_ard(cell: Cell, scene: Scene, reference=None, out_dir: Path | None = None) -> S2Result:
    """Build the S2 ARD GeoTIFF for one (cell, date). Returns an S2Result (never raises)."""
    t0 = time.time()
    res = S2Result(cell.cell_id, scene.obs_date.isoformat(), "failed", scene.collection, scene.acquisition_ids)
    try:
        items: list[pystac.Item] = list(scene.items)
        # 1. SCL per granule on the cell grid
        scls = [read_on_grid(it.assets["scl"].href, cell, Resampling.nearest) for it in items]
        # 2. order granules: clear fraction (1 % bins) desc, then native-CRS first
        def key(i):
            native = str(items[i].properties.get("proj:code") or items[i].properties.get("proj:epsg")) in \
                (cell.crs, cell.crs.split(":")[-1])
            return (-round(float(scl_clear(scls[i]).mean()) * 100), 0 if native else 1, items[i].id)
        order = sorted(range(len(items)), key=key)
        items = [items[i] for i in order]
        scls = [scls[i] for i in order]
        idx = mosaic_index(scls)
        scl = mosaic({i: s[None] for i, s in enumerate(scls)}, idx, 1, np.uint8)[0]
        res.scl_valid_fraction = float(scl_clear(scl).mean())
        res.processing_baseline = ",".join(sorted({str(it.properties.get("s2:processing_baseline")) for it in items}))
        if res.scl_valid_fraction < MIN_VALID:
            res.status = "skipped"
            res.valid_fraction = res.scl_valid_fraction
            return res
        # 3. reflectance of contributing granules, harmonised
        stacks: dict[int, np.ndarray] = {}
        offsets_used, sources = [], []
        for i, it in enumerate(items):
            if not np.any(idx == i):
                continue
            arr = np.stack([read_on_grid(it.assets[ASSET_KEYS[b]].href, cell, Resampling.bilinear)
                            for b in REFL_BANDS])
            rule = boa_offset(it.properties, scene.collection)
            emp, stat = empirical_offset(arr, scl_clear(scls[i]) & np.all(arr > 0, axis=0))
            if rule is None:
                if emp is None:
                    log.warning("%s %s %s: offset ambiguous in metadata and inconclusive in data (stat=%s) "
                                "-> granule excluded from mosaic", cell.cell_id, scene.obs_date, it.id, stat)
                    res.extra["granules_excluded"] = res.extra.get("granules_excluded", 0) + 1
                    idx[idx == i] = 255
                    continue
                off, src = emp, "empirical(metadata ambiguous)"
                res.extra["offset_from_data"] = res.extra.get("offset_from_data", 0) + 1
            elif emp is not None and emp != rule:
                # Definitive metadata rules (proven on same-datatake pairs) are never overridden: the
                # detector is fooled by SCL-missed shadows / haze in partly cloudy scenes. Record as QA.
                log.debug("%s %s %s: offset rule=%d, detector says %d (stat=%.0f) -> keeping rule (QA count)",
                         cell.cell_id, scene.obs_date, it.id, rule, emp, stat)
                off, src = rule, "metadata(detector_disagrees)"
                res.offset_overrides += 1
            else:
                off, src = rule, "metadata" + ("+data" if emp == rule else "")
            h = np.empty_like(arr)
            for b in range(arr.shape[0]):
                h[b], c = harmonise(arr[b], off)
                res.clipped += c
            stacks[i] = h
            offsets_used.append(f"{it.id}:{off}:{src}:{'' if stat is None else round(stat)}")
            sources.append(it.id)
        refl = mosaic(stacks, idx, len(REFL_BANDS))
        refl[:, idx == 255] = 0
        scl[idx == 255] = 0
        valid = valid_mask(scl, refl)
        res.valid_fraction = float(valid.mean())
        # 4. co-registration QA vs the cell reference date (measure only)
        if reference is not None:
            from llw.imagery.coreg import measure_shift
            if reference.date == res.obs_date:
                ref_b08, ref_valid = refl[REFL_BANDS.index("B08")], valid
            else:
                ref_b08, ref_valid = reference.arrays()
            res.coreg = measure_shift(ref_b08, ref_valid, refl[REFL_BANDS.index("B08")], valid,
                                      res.obs_date, reference.date)
        # 5. write COG
        tags = {
            "acquisition_ids": ",".join(scene.acquisition_ids),
            "mosaic_sources": ",".join(sources),
            "processing_baseline": res.processing_baseline,
            "stac_collection": scene.collection,
            "sensor": "Sentinel-2 MSI L2A",
            "platforms": ",".join(sorted({str(it.properties.get("platform")) for it in items})),
            "obs_date": res.obs_date,
            "harmonisation": "reflectance*10000; BOA_ADD_OFFSET removed where present; valid DN<=offset clipped to 1",
            "boa_offset_per_granule": ";".join(offsets_used),
            "clipped_pixels": str(res.clipped),
            "valid_fraction": f"{res.valid_fraction:.5f}",
            "scl_valid_fraction": f"{res.scl_valid_fraction:.5f}",
            "valid_definition": "SCL not in {0,1,3,8,9,10} and all reflectance bands > 0",
            "resampling": "reflectance bilinear (identity on aligned grids), SCL nearest",
            "cell_id": cell.cell_id,
        }
        if res.coreg is not None:
            tags.update(res.coreg.tags())
        out_dir = out_dir or ard_dir(cell.cell_id, "s2")
        path = out_dir / f"{res.obs_date}.tif"
        data = np.concatenate([refl, scl[None].astype(np.uint16)], axis=0)
        write_cog(path, data, cell, BANDS, nodata=0, tags=tags)
        res.path = path
        res.sha256 = sha256_file(path)
        res.bytes_written = path.stat().st_size
        res.status = "written"
    except Exception as e:  # noqa: BLE001
        res.status = "failed"
        res.error = f"{type(e).__name__}: {e}"[:500]
        log.error("S2 %s %s failed: %s", cell.cell_id, scene.obs_date, res.error)
    finally:
        res.seconds = time.time() - t0
    return res


def write_cog(path: Path, data: np.ndarray, cell: Cell, descriptions: list[str], nodata: float,
              tags: dict[str, str], predictor: int | None = None) -> None:
    """Write (bands, H, W) on the exact cell grid as a DEFLATE COG, atomically (tmp + rename)."""
    count, h, w = data.shape
    assert (h, w) == (cell.height, cell.width), "array does not match cell grid"
    dtype = data.dtype.name
    pred = predictor or (3 if dtype.startswith("float") else 2)
    prof = dict(driver="GTiff", width=w, height=h, count=count, dtype=dtype, crs=cell.crs,
                transform=cell.transform, nodata=nodata)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}_{id(data)}")
    with MemoryFile() as mem:
        with mem.open(**prof) as ds:
            ds.write(data)
            for i, d in enumerate(descriptions, start=1):
                ds.set_band_description(i, d)
            ds.update_tags(**tags)
        with mem.open() as ds:
            rio_copy(ds, tmp, driver="COG", COMPRESS="DEFLATE", PREDICTOR=str(pred), LEVEL="6", BLOCKSIZE="512",
                     BIGTIFF="NO", NUM_THREADS="2")
    os.replace(tmp, path)


def ard_relpath(path: Path) -> str:
    return rel_uri(path)
