"""Empirical verification of the S2 BOA offset handling per collection / baseline / flag.

For a cell, samples clear scenes from both Earth Search collections across every
(collection, processing_baseline, earthsearch:boa_offset_applied) combination and measures, on SCL-clear
pixels of the raw DN (before harmonisation):
  * p1 of the per-pixel minimum over the 10 reflectance bands (offset detector, see s2_ard.empirical_offset)
  * median B12 and B08 over SCL water (class 6) pixels (dark target)
and reports what `s2_ard.boa_offset` decides for the item. It also pairs the *same acquisition* from
both collections (identical datatake) to measure the DN difference directly.

  .venv/bin/python -m llw.imagery.harmonisation_check --cell C01 --out data/ard/_harmonisation_check.csv
"""
from __future__ import annotations

import argparse
import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np
import pandas as pd
from rasterio.enums import Resampling

from llw.imagery.common import cells_by_id
from llw.imagery.s2_ard import ASSET_KEYS, REFL_BANDS, boa_offset, empirical_offset, read_on_grid, scl_clear
from llw.imagery.stac import search_items
from llw.config import settings

log = logging.getLogger("llw.imagery.harm")


def measure(cell, it, coll) -> dict:
    scl = read_on_grid(it.assets["scl"].href, cell, Resampling.nearest)
    arr = np.stack([read_on_grid(it.assets[ASSET_KEYS[b]].href, cell, Resampling.bilinear) for b in REFL_BANDS])
    clear = scl_clear(scl) & np.all(arr > 0, axis=0)
    water = (scl == 6) & clear
    emp, stat = empirical_offset(arr, clear)
    mins = arr[:, clear].min(axis=0) if clear.sum() else np.array([np.nan])
    pct = {f"minband_p{q}": float(np.percentile(mins, q)) for q in (1, 5, 10, 25, 50)}
    p = it.properties
    return {"collection": coll, "item": it.id, "date": it.datetime.date().isoformat(), "tile": p.get("grid:code"),
            "baseline": p.get("s2:processing_baseline"), "boa_offset_applied_flag": p.get("earthsearch:boa_offset_applied"),
            "raster_bands_offset": it.assets["red"].extra_fields.get("raster:bands", [{}])[0].get("offset"),
            "clear_frac": float(clear.mean()), "p1_minband_dn": stat, "water_px": int(water.sum()),
            "water_B08_med": float(np.median(arr[6][water])) if water.sum() > 100 else None,
            "water_B12_med": float(np.median(arr[9][water])) if water.sum() > 100 else None,
            "rule_offset": boa_offset(p, coll), "empirical_offset": emp,
            "scene_cloud": p.get("eo:cloud_cover"), **pct}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cell", default="C01")
    ap.add_argument("--per-combo", type=int, default=3)
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-cloud", type=float, default=5.0)
    ap.add_argument("--sort", choices=["clear", "random"], default="clear")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cell = cells_by_id([a.cell])[0]
    s = settings()
    picks = []
    pairs_by_datatake = defaultdict(dict)
    for coll in ("sentinel-2-c1-l2a", "sentinel-2-l2a"):
        items = search_items(s.stac_s2_url, coll, cell.bbox_wgs84, date(2018, 1, 1), date(2026, 10, 31))
        items = [i for i in items if (i.properties.get("eo:cloud_cover") or 100) < a.max_cloud]
        combos = defaultdict(list)
        import random
        random.seed(0)
        order = sorted(items, key=lambda i: i.properties.get("eo:cloud_cover")) if a.sort == "clear" \
            else random.sample(items, len(items))
        for it in order:
            p = it.properties
            combos[(p.get("s2:processing_baseline"), p.get("earthsearch:boa_offset_applied"))].append(it)
            pairs_by_datatake[(p.get("s2:datatake_id"), p.get("grid:code"))][coll] = it
        for k, its in combos.items():
            picks += [(it, coll) for it in its[: a.per_combo]]
    # same-datatake pairs across collections, a few per year, to measure the DN difference directly
    pair_items = [v for v in pairs_by_datatake.values() if len(v) == 2]
    by_year = defaultdict(list)
    for v in pair_items:
        by_year[v["sentinel-2-c1-l2a"].datetime.year].append(v)
    for y, vs in by_year.items():
        for v in vs[:2]:
            picks += [(v["sentinel-2-c1-l2a"], "sentinel-2-c1-l2a"), (v["sentinel-2-l2a"], "sentinel-2-l2a")]
    picks = list({(it.id, coll): (it, coll) for it, coll in picks}.values())
    log.info("measuring %d items", len(picks))
    with ThreadPoolExecutor(12) as ex:
        rows = list(ex.map(lambda ic: _safe(cell, *ic), picks))
    df = pd.DataFrame([r for r in rows if r])
    out = a.out or (s.data_dir / "ard" / "_harmonisation_check.csv")
    df.sort_values(["collection", "baseline", "date"]).to_csv(out, index=False)
    pd.set_option("display.width", 250)
    print(df.groupby(["collection", "baseline", "boa_offset_applied_flag"], dropna=False).agg(
        n=("item", "count"), p1_minband=("p1_minband_dn", "median"), water_B12=("water_B12_med", "median"),
        rule=("rule_offset", "first"), emp=("empirical_offset", lambda x: sorted(set(x.dropna())))).to_string())
    # paired difference
    df["datatake"] = df.item
    print(f"\nwritten {out}")


def _safe(cell, it, coll):
    try:
        return measure(cell, it, coll)
    except Exception as e:  # noqa: BLE001
        log.warning("%s: %s", it.id, e)
        return None


if __name__ == "__main__":
    main()
