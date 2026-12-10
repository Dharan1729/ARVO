"""Weak-label pipeline: ESA WorldCover 2021 -> land-state ids on each cell grid, + spectral cleaning.

Outputs (CONTRACTS §3):
  data/labels/{cell}/worldcover2021_raw.tif      WorldCover codes on the cell grid (provenance)
  data/labels/{cell}/worldcover2021.tif          static cleaned label, uint8 class ids (0 = ignore)
  data/labels/{cell}/water_freq_2021.tif         uint8 water frequency*100 (255 = <min_clear_obs) used by rules
  data/labels/{cell}/s2_2021/{date}_label.tif    per-date label (static + per-date rules + cloud mask)
  data/labels/label_stats.json, label_report.md  counts per class and per rule

Labels are WEAK: WorldCover v200 reports ~76.7% global overall accuracy (Zanaga et al. 2022) and is
an annual product, while our classes are per-date states. Cleaning is deliberately conservative:
it mostly converts doubtful pixels to ignore (0) and relabels only one well-defined case
(cropland/grass that is bare soil on a given date -> S). Every rule's pixel count is reported.

CLI: python -m llw.ml.labels [--cells C01,C02] [--skip-download] [--no-perdate]
"""
from __future__ import annotations

import argparse
import json
import logging
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import rasterio
import yaml
from rasterio.enums import Resampling
from rasterio.warp import reproject, transform_bounds
from rasterio.windows import from_bounds

from llw.config import REPO_ROOT, settings
from llw.grid import Cell, load_pilot_cells
from llw.ml import classes as C
from llw.ml.ard import compute_indices, list_s2_dates, read_s2

log = logging.getLogger("llw.ml.labels")
LABEL_CFG = REPO_ROOT / "config" / "ml" / "labels.yaml"
WC_TREE, WC_SHRUB, WC_GRASS, WC_CROP, WC_BUILT, WC_BARE, WC_WATER, WC_WETLAND = 10, 20, 30, 40, 50, 60, 80, 90


def load_label_cfg(path: Path | None = None) -> dict:
    return yaml.safe_load(Path(path or LABEL_CFG).read_text())


def labels_dir(cell_id: str) -> Path:
    return settings().data_dir / "labels" / cell_id


# ----------------------------------------------------------------------------- WorldCover
def worldcover_tiles(bbox_wgs84) -> list[str]:
    """3x3 degree tile names (lower-left corner) intersecting a lon/lat bbox, e.g. N15E078."""
    lon0, lat0, lon1, lat1 = bbox_wgs84
    out = []
    for la in range(math.floor(lat0 / 3) * 3, math.floor((lat1 - 1e-9) / 3) * 3 + 1, 3):
        for lo in range(math.floor(lon0 / 3) * 3, math.floor((lon1 - 1e-9) / 3) * 3 + 1, 3):
            out.append(f"{'N' if la >= 0 else 'S'}{abs(la):02d}{'E' if lo >= 0 else 'W'}{abs(lo):03d}")
    return out


def map_worldcover(wc: np.ndarray, mapping: dict | None = None) -> np.ndarray:
    """WorldCover codes -> land-state class ids (uint8; unmapped -> ignore)."""
    mapping = mapping or load_label_cfg()["worldcover"]["mapping"]
    lut = np.zeros(256, np.uint8)
    lut[:] = C.IGNORE
    for code, cls in mapping.items():
        lut[int(code)] = C.load_taxonomy().id_of(cls)
    return lut[wc]


def _write(path: Path, arr: np.ndarray, cell: Cell, nodata=None, desc: str | None = None, tags: dict | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = arr if arr.ndim == 3 else arr[None]
    prof = dict(driver="GTiff", width=cell.width, height=cell.height, count=arr.shape[0], dtype=arr.dtype,
                crs=cell.crs, transform=cell.transform, tiled=True, blockxsize=256, blockysize=256,
                compress="deflate", nodata=nodata)
    with rasterio.open(path, "w", **prof) as dst:
        dst.write(arr)
        if desc:
            dst.set_band_description(1, desc)
        if tags:
            dst.update_tags(**{k: str(v) for k, v in tags.items()})


def fetch_worldcover(cell: Cell, cfg: dict) -> np.ndarray:
    """Windowed COG read of the WorldCover tiles covering `cell`, nearest-reprojected onto the cell grid."""
    dst = np.zeros((cell.height, cell.width), np.uint8)
    l, b, r, t = transform_bounds(cell.crs, "EPSG:4326", *cell.bounds, densify_pts=21)
    pad = 0.002
    tiles = worldcover_tiles((l, b, r, t))
    for tile in tiles:
        url = "/vsicurl/" + cfg["worldcover"]["url_template"].format(tile=tile)
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_MAX_RETRY="5", GDAL_HTTP_RETRY_DELAY="2"):
            with rasterio.open(url) as src:
                sb = src.bounds
                ib = (max(l - pad, sb.left), max(b - pad, sb.bottom), min(r + pad, sb.right), min(t + pad, sb.top))
                if ib[0] >= ib[2] or ib[1] >= ib[3]:
                    continue
                win = from_bounds(*ib, transform=src.transform).round_offsets().round_lengths()
                arr = src.read(1, window=win)
                tmp = np.zeros_like(dst)
                reproject(arr, tmp, src_transform=src.window_transform(win), src_crs=src.crs, src_nodata=0,
                          dst_transform=cell.transform, dst_crs=cell.crs, dst_nodata=0, resampling=Resampling.nearest)
                dst = np.where(dst == 0, tmp, dst)
        log.info("%s: WorldCover tile %s read", cell.cell_id, tile)
    return dst


# ----------------------------------------------------------------------------- cleaning rules
def water_frequency(cell_id: str, year: int, cfg: dict) -> tuple[np.ndarray, np.ndarray, list]:
    """Per-pixel fraction of clear observations in `year` that are water (index > thr) and clear count."""
    from datetime import date as _d
    dates = list_s2_dates(cell_id, _d(year, 1, 1), _d(year, 12, 31))
    nwat = ncl = None
    for _, p in dates:
        refl, _, valid = read_s2(p)
        idx = compute_indices(refl, [cfg["water_index"]])[0]
        if nwat is None:
            nwat = np.zeros(valid.shape, np.int32)
            ncl = np.zeros(valid.shape, np.int32)
        ncl += valid
        nwat += valid & (idx > cfg["water_thr"])
    if nwat is None:
        return None, None, dates
    with np.errstate(divide="ignore", invalid="ignore"):
        freq = np.where(ncl > 0, nwat / np.maximum(ncl, 1), np.nan).astype(np.float32)
    return freq, ncl, dates


def static_clean(mapped: np.ndarray, freq: np.ndarray | None, nclear: np.ndarray | None, cfg: dict
                 ) -> tuple[np.ndarray, dict]:
    """Static (annual) spectral-consistency rules. Returns cleaned label and per-rule pixel counts."""
    out = mapped.copy()
    stats: dict[str, int] = {}
    if freq is None:
        stats["no_ard_static_rules_skipped"] = int((mapped > 0).sum())
        return out, stats
    few = (nclear < cfg["min_clear_obs"]) & (out > 0)
    stats["R0_few_clear_obs_to_ignore"] = int(few.sum())
    out[few] = C.IGNORE
    f = np.nan_to_num(freq, nan=0.0)
    r1 = (out == C.W) & (f < cfg["w_min_water_freq"])
    stats["R1_W_rarely_water_to_ignore"] = int(r1.sum())
    out[r1] = C.IGNORE
    r2 = np.isin(out, [C.V, C.S, C.I]) & (f >= cfg["nonw_max_water_freq"])
    stats["R2_land_persistently_water_to_ignore"] = int(r2.sum())
    out[r2] = C.IGNORE
    r2b = (out == C.WV) & (f >= cfg["wv_max_water_freq"])
    stats["R2b_WV_mostly_open_water_to_ignore"] = int(r2b.sum())
    out[r2b] = C.IGNORE
    k = int(cfg.get("boundary_ignore_px", 0))
    if k > 0:
        from scipy.ndimage import binary_dilation, binary_erosion
        w = out == C.W
        band = binary_dilation(w, iterations=k) & ~binary_erosion(w, iterations=k)
        stats["Rb_W_boundary_to_ignore"] = int((band & (out > 0)).sum())
        out[band] = C.IGNORE
    return out, stats


def per_date_label(static: np.ndarray, wc_raw: np.ndarray, refl: np.ndarray, valid: np.ndarray, cfg: dict,
                   water_freq: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Per-date label from the static label + that date's spectra. Masked (cloud/shadow/nodata) -> 0.

    Rules (counts returned):
      R3 W not water on date (MNDWI <= water_thr)                      -> ignore
      R4 non-W with MNDWI > strong_water_thr (flooded field/wet season) -> ignore
      R5 WC cropland/grass, NDVI < crop_bare_ndvi and BSI > bsi_thr    -> S   (only relabel rule)
      R5b WC cropland/grass, NDVI < crop_bare_ndvi, BSI <= bsi_thr     -> ignore (neither green nor clearly bare)
      R6 WC tree/shrub with NDVI < crop_bare_ndvi                       -> ignore
      R7 S with NDVI > bare_green_ndvi                                  -> ignore
      R8 WV with MNDWI > strong_water_thr and NDVI < 0.1                -> ignore
      R9 water_freq >= wv.min_water_freq, NDVI >= wv.ndvi_min, MNDWI >= wv.mndwi_min -> WV (pseudo-label)
      R10 water_freq >= wp.min_water_freq and water on date, static not W -> W
    """
    ind = compute_indices(refl, ["MNDWI", "NDVI", "BSI"])
    mndwi, ndvi, bsi = ind[0], ind[1], ind[2]
    lab = static.copy()
    st: dict[str, int] = {}

    def apply(name, mask, value):
        m = mask & valid & (lab > 0)
        st[name] = int(m.sum())
        lab[m] = value

    apply("R3_W_dry_on_date_to_ignore", (static == C.W) & (mndwi <= cfg["water_thr"]), C.IGNORE)
    apply("R4_land_flooded_on_date_to_ignore", (static != C.W) & (static != C.WV) & (mndwi > cfg["strong_water_thr"]), C.IGNORE)
    crop = np.isin(wc_raw, [WC_CROP, WC_GRASS]) & (static == C.V)
    low = ndvi < cfg["crop_bare_ndvi"]
    notwet = mndwi <= cfg["water_thr"]
    apply("R5_crop_bare_on_date_to_S", crop & low & (bsi > cfg["crop_bare_bsi"]) & notwet, C.S)
    apply("R5b_crop_lowNDVI_ambiguous_to_ignore", crop & low & (bsi <= cfg["crop_bare_bsi"]) & (lab == C.V), C.IGNORE)
    apply("R6_woody_lowNDVI_to_ignore", np.isin(wc_raw, [WC_TREE, WC_SHRUB]) & (static == C.V) & low, C.IGNORE)
    apply("R7_bare_green_to_ignore", (static == C.S) & (ndvi > cfg["bare_green_ndvi"]), C.IGNORE)
    apply("R8_WV_open_water_to_ignore", (static == C.WV) & (mndwi > cfg["strong_water_thr"]) & (ndvi < 0.1), C.IGNORE)
    if water_freq is not None:
        f = np.nan_to_num(water_freq, nan=0.0)
        wv = cfg.get("wv_pseudo", {})
        if wv.get("enabled"):
            m = valid & (f >= wv["min_water_freq"]) & (ndvi >= wv["ndvi_min"]) & (mndwi >= wv["mndwi_min"]) & (lab != C.WV)
            st["R9_wet_vegetation_pseudo_WV"] = int(m.sum())
            lab[m] = C.WV
        wp = cfg.get("w_persistent", {})
        if wp.get("enabled"):
            m = valid & (f >= wp["min_water_freq"]) & (mndwi > cfg["water_thr"]) & (lab != C.W) & (static != C.W)
            m &= ~((ndvi >= wv.get("ndvi_min", 1)) & wv.get("enabled", False))
            st["R10_persistent_water_to_W"] = int(m.sum())
            lab[m] = C.W
    st["masked_cloud_nodata"] = int((~valid & (static > 0)).sum())
    lab[~valid] = C.IGNORE
    return lab, st


def class_counts(arr: np.ndarray) -> dict[str, int]:
    T = C.load_taxonomy()
    cnt = np.bincount(arr.ravel(), minlength=T.num_ids)
    d = {"ignore": int(cnt[T.ignore_index])}
    d.update({c.code: int(cnt[c.id]) for c in T.classes})
    return d


# ----------------------------------------------------------------------------- driver
def build_cell(cell: Cell, cfg: dict, skip_download: bool, perdate: bool) -> dict:
    ld = labels_dir(cell.cell_id)
    raw_p = ld / "worldcover2021_raw.tif"
    if skip_download and raw_p.exists():
        with rasterio.open(raw_p) as s:
            wc = s.read(1)
    else:
        wc = fetch_worldcover(cell, cfg)
        _write(raw_p, wc, cell, nodata=0, desc="ESA_WorldCover_2021_v200",
               tags={"source": cfg["worldcover"]["url_template"], "resampling": "nearest"})
    wc_counts = {int(k): int(v) for k, v in zip(*np.unique(wc, return_counts=True))}
    mapped = map_worldcover(wc, cfg["worldcover"]["mapping"])
    cc = cfg["clean"]
    freq, ncl, dates = water_frequency(cell.cell_id, cc["year"], cc)
    static, sstats = static_clean(mapped, freq, ncl, cc)
    _write(ld / "worldcover2021.tif", static, cell, nodata=None, desc="landstate_weak_label",
           tags={"rules": json.dumps(cc), "static_rule_counts": json.dumps(sstats), "n_dates": len(dates)})
    if freq is not None:
        fq = np.where(ncl >= cc["min_clear_obs"], np.round(np.nan_to_num(freq) * 100), 255).astype(np.uint8)
        _write(ld / "water_freq_2021.tif", fq, cell, nodata=255, desc=f"{cc['water_index']}>thr frequency %")
    rep = {"cell_id": cell.cell_id, "stratum": cell.stratum, "worldcover_codes": wc_counts,
           "mapped": class_counts(mapped), "static_clean": class_counts(static), "static_rules": sstats,
           "n_dates_2021": len(dates)}
    if perdate and dates:
        agg: dict[str, int] = defaultdict(int)
        agg_cls: dict[str, int] = defaultdict(int)
        for dt, p in dates:
            refl, _, valid = read_s2(p)
            lab, st = per_date_label(static, wc, refl, valid, cc, freq)
            _write(ld / f"s2_{cc['year']}" / f"{dt.isoformat()}_label.tif", lab, cell, nodata=None,
                   desc="landstate_weak_label_per_date", tags={"rule_counts": json.dumps(st),
                                                               "valid_fraction": float(valid.mean())})
            for k, v in st.items():
                agg[k] += v
            for k, v in class_counts(lab).items():
                agg_cls[k] += v
        rep["per_date_rules_total"] = dict(agg)
        rep["per_date_class_pixels_total"] = dict(agg_cls)
    return rep


def write_report(reports: list[dict], cfg: dict) -> None:
    out = settings().data_dir / "labels"
    (out / "label_stats.json").write_text(json.dumps({"config": cfg, "cells": reports}, indent=2))
    T = C.load_taxonomy()
    codes = ["ignore"] + [c for c in T.codes]
    lines = ["# Weak-label statistics (ESA WorldCover 2021 v200 -> land-state, spectrally cleaned)", "",
             "Labels are weak: WorldCover v200 global overall accuracy ~76.7% (Zanaga et al. 2022); annual product "
             "vs per-date states. Rules: see `config/ml/labels.yaml` and `llw/ml/labels.py`.", "",
             "## Static label pixels per class (mapped -> cleaned)", "",
             "| cell | stage | " + " | ".join(codes) + " |", "|" + "---|" * (len(codes) + 2)]
    for r in reports:
        for stage in ("mapped", "static_clean"):
            lines.append(f"| {r['cell_id']} | {stage} | " + " | ".join(str(r[stage].get(c, 0)) for c in codes) + " |")
    lines += ["", "## Static rule counts (pixels changed)", ""]
    for r in reports:
        lines.append(f"- **{r['cell_id']}** ({r['n_dates_2021']} dates): " +
                     ", ".join(f"{k}={v}" for k, v in r["static_rules"].items()))
    if any("per_date_rules_total" in r for r in reports):
        lines += ["", "## Per-date rule counts (pixel-dates changed, summed over 2021 dates)", ""]
        for r in reports:
            if "per_date_rules_total" in r:
                lines.append(f"- **{r['cell_id']}**: " + ", ".join(f"{k}={v}" for k, v in r["per_date_rules_total"].items()))
        lines += ["", "## Per-date label pixel-dates per class (after rules + cloud mask)", "",
                  "| cell | " + " | ".join(codes) + " |", "|" + "---|" * (len(codes) + 1)]
        for r in reports:
            if "per_date_class_pixels_total" in r:
                lines.append(f"| {r['cell_id']} | " + " | ".join(str(r["per_date_class_pixels_total"].get(c, 0)) for c in codes) + " |")
    (out / "label_report.md").write_text("\n".join(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cells", default="all")
    ap.add_argument("--skip-download", action="store_true", help="reuse worldcover2021_raw.tif if present")
    ap.add_argument("--no-perdate", action="store_true")
    ap.add_argument("--no-db", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_label_cfg()
    cells = [c for c in load_pilot_cells() if a.cells == "all" or c.cell_id in a.cells.split(",")]
    run_id = None
    if not a.no_db:
        try:
            from llw.db import start_run
            run_id = start_run("LABELS", {"cells": [c.cell_id for c in cells], "cfg": cfg})
        except Exception as e:  # noqa: BLE001
            log.warning("DB unavailable, not logging pipeline_run: %s", e)
    reports = []
    for cell in cells:
        reports.append(build_cell(cell, cfg, a.skip_download, not a.no_perdate))
        log.info("%s: %s", cell.cell_id, reports[-1]["static_clean"])
    write_report(reports, cfg)
    if run_id:
        from llw.db import finish_run
        finish_run(run_id, "OK", {"cells": {r["cell_id"]: {"static_rules": r["static_rules"],
                                                          "per_date": r.get("per_date_rules_total")} for r in reports}})


if __name__ == "__main__":
    main()
