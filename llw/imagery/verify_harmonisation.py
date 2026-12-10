"""Cross-collection verification of the S2 BOA-offset decision on stable pixels.

For fallback items (`sentinel-2-l2a`, used for the 2022 c1 gap) the offset state is checked *against the
c1 archive*, independently of the per-granule detector:

  raw mode: for each fallback item (same MGRS tile), take the nearest-in-time clear c1 item of the same tile
            (same datatake when it exists). Stable pixels = clear in both AND same SCL class in both,
            class 6 (water: deep reservoirs/tanks, dark in NIR/SWIR) or class 5 (not-vegetated: built-up/bare,
            bright). Median raw-DN difference (c1 - l2a) per band:
              ~ +1000 -> the l2a item has NO offset (c1 always has it)  -> correct subtraction 0
              ~ 0     -> the l2a item HAS the offset                    -> correct subtraction 1000
            The verdict is compared with the pipeline's decision (`boa_offset` rule, else `empirical_offset`).
  ard mode: on finished ARD files, for every fallback-collection date the median harmonised difference vs the
            nearest c1-built ARD on the same stable pixel set must be ~0 (|d| << 1000).

  .venv/bin/python -m llw.imagery.verify_harmonisation raw --cell C01 --start 2021-11-01 --end 2023-02-28
  .venv/bin/python -m llw.imagery.verify_harmonisation ard --cells all
"""
from __future__ import annotations

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np
import pandas as pd
import rasterio
from rasterio.enums import Resampling

from llw.config import settings
from llw.imagery.common import cells_by_id
from llw.imagery.s2_ard import (ASSET_KEYS, C1_COLLECTION, REFL_BANDS, boa_offset, empirical_offset,
                                read_on_grid, scl_clear)
from llw.imagery.stac import S2_FALLBACK_COLLECTION, search_items

log = logging.getLogger("llw.imagery.verify")
CHECK_BANDS = ["B02", "B04", "B08", "B11", "B12"]
STABLE_CLASSES = {6: "water", 5: "built_bare"}
MIN_PX = 500


def _read(cell, it):
    scl = read_on_grid(it.assets["scl"].href, cell, Resampling.nearest)
    arr = {b: read_on_grid(it.assets[ASSET_KEYS[b]].href, cell, Resampling.bilinear) for b in REFL_BANDS}
    return scl, arr


def raw_mode(cell, start: date, end: date, max_days: int, workers: int) -> pd.DataFrame:
    s = settings()
    fb = search_items(s.stac_s2_url, S2_FALLBACK_COLLECTION, cell.bbox_wgs84, start, end)
    c1 = search_items(s.stac_s2_url, C1_COLLECTION, cell.bbox_wgs84, date(start.year - 1, 10, 1), date(end.year + 1, 3, 31))
    c1 = [i for i in c1 if (i.properties.get("eo:cloud_cover") or 100) < 20]
    fb = [i for i in fb if (i.properties.get("eo:cloud_cover") or 100) < 40 and i.datetime.year == 2022]
    pairs = []
    for it in fb:
        tile = it.properties.get("grid:code")
        same = [c for c in c1 if c.properties.get("grid:code") == tile]
        if not same:
            continue
        best = min(same, key=lambda c: abs((c.datetime - it.datetime).days))
        if abs((best.datetime - it.datetime).days) <= max_days:
            pairs.append((it, best))
    log.info("%s: %d fallback items paired with c1 (<= %d days)", cell.cell_id, len(pairs), max_days)

    def one(pair):
        it, ref = pair
        try:
            scl_a, a = _read(cell, it)
            scl_b, b = _read(cell, ref)
        except Exception as e:  # noqa: BLE001
            log.warning("%s: %s", it.id, e)
            return []
        stack_a = np.stack([a[x] for x in REFL_BANDS])
        rule = boa_offset(it.properties, S2_FALLBACK_COLLECTION)
        emp, stat = empirical_offset(stack_a, scl_clear(scl_a) & np.all(stack_a > 0, axis=0))
        decided = rule if rule is not None else emp
        rows = []
        for cls, name in STABLE_CLASSES.items():
            m = (scl_a == cls) & (scl_b == cls) & np.all(stack_a > 0, axis=0)
            if m.sum() < MIN_PX:
                continue
            d = {bd: float(np.median(b[bd][m].astype(np.int32) - a[bd][m].astype(np.int32))) for bd in CHECK_BANDS}
            md = float(np.median(list(d.values())))
            verdict = 0 if abs(md - 1000) < 250 else (1000 if abs(md) < 250 else None)
            rows.append({"cell_id": cell.cell_id, "l2a_item": it.id, "l2a_date": it.datetime.date().isoformat(),
                         "baseline": it.properties.get("s2:processing_baseline"),
                         "boa_offset_applied_flag": it.properties.get("earthsearch:boa_offset_applied"),
                         "c1_item": ref.id, "days_apart": abs((ref.datetime - it.datetime).days),
                         "same_datatake": ref.properties.get("s2:datatake_id") == it.properties.get("s2:datatake_id"),
                         "stable_class": name, "n_px": int(m.sum()), **{f"d_{k}": v for k, v in d.items()},
                         "median_diff": md, "verdict_offset": verdict, "rule": rule, "detector": emp,
                         "detector_stat": stat, "pipeline_offset": decided,
                         "agree": (verdict is not None and decided == verdict)})
        return rows

    with ThreadPoolExecutor(workers) as ex:
        rows = [r for rs in ex.map(one, pairs) for r in rs]
    return pd.DataFrame(rows)


def ard_mode(cells) -> pd.DataFrame:
    rows = []
    root = settings().data_dir / "ard"
    for cell in cells:
        sdir = root / cell.cell_id / "s2"
        meta = {}
        for p in sorted(sdir.glob("????-??-??.tif")):
            with rasterio.open(p) as src:
                meta[p.stem] = src.tags().get("stac_collection")
        c1_dates = sorted(d for d, c in meta.items() if c == C1_COLLECTION)
        for d, c in meta.items():
            if c != S2_FALLBACK_COLLECTION or not c1_dates:
                continue
            near = min(c1_dates, key=lambda x: abs((date.fromisoformat(x) - date.fromisoformat(d)).days))
            with rasterio.open(sdir / f"{d}.tif") as A, rasterio.open(sdir / f"{near}.tif") as B:
                a, b = A.read(), B.read()
            for cls, name in STABLE_CLASSES.items():
                m = (a[-1] == cls) & (b[-1] == cls) & np.all(a[:-1] > 0, axis=0) & np.all(b[:-1] > 0, axis=0)
                if m.sum() < MIN_PX:
                    continue
                diffs = {bd: float(np.median(b[REFL_BANDS.index(bd)][m].astype(np.int32)
                                             - a[REFL_BANDS.index(bd)][m].astype(np.int32))) for bd in CHECK_BANDS}
                rows.append({"cell_id": cell.cell_id, "fallback_date": d, "c1_date": near,
                             "days_apart": abs((date.fromisoformat(near) - date.fromisoformat(d)).days),
                             "stable_class": name, "n_px": int(m.sum()), **{f"d_{k}": v for k, v in diffs.items()},
                             "median_diff": float(np.median(list(diffs.values())))})
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["raw", "ard"])
    ap.add_argument("--cell", default="C01")
    ap.add_argument("--cells", default="all")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2022, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2022, 12, 31))
    ap.add_argument("--max-days", type=int, default=20)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 500)
    out = settings().data_dir / "ard"
    if a.mode == "raw":
        df = raw_mode(cells_by_id([a.cell])[0], a.start, a.end, a.max_days, a.workers)
        p = out / f"_harmonisation_verify_raw_{a.cell}.csv"
        df.to_csv(p, index=False)
        if df.empty:
            print("no pairs")
            return
        cols = ["l2a_date", "baseline", "boa_offset_applied_flag", "days_apart", "same_datatake", "stable_class",
                "n_px", "d_B04", "d_B08", "d_B12", "median_diff", "verdict_offset", "pipeline_offset", "agree"]
        print(df[cols].round(0).to_string())
        print("\nby (baseline, flag):")
        print(df.groupby(["baseline", "boa_offset_applied_flag", "verdict_offset"], dropna=False).size().to_string())
        dec = df[df.verdict_offset.notna()]
        print(f"\nverdicts={len(dec)} pipeline agrees={int(dec.agree.sum())} disagrees={int((~dec.agree.astype(bool)).sum())}")
    else:
        cells = cells_by_id(None if a.cells == "all" else a.cells.split(","))
        df = ard_mode(cells)
        p = out / "_harmonisation_verify_ard.csv"
        df.to_csv(p, index=False)
        if df.empty:
            print("no fallback ARD")
            return
        print(df.groupby(["cell_id", "stable_class"]).median_diff.describe().round(1).to_string())
        print(f"\n|median_diff| > 300 (would indicate a 1000-DN error): {int((df.median_diff.abs() > 300).sum())} of {len(df)}")
    print(f"written {p}")


if __name__ == "__main__":
    main()
