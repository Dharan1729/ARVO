"""Measure realistic Sentinel-2 observation cadence over pilot AOIs.

Two measurements per AOI:
 1. Catalogue level (2017-01 .. 2026-10): distinct acquisition dates per month,
    and dates whose *scene-level* cloud cover is < 20 %  (cheap proxy).
 2. Pixel level (2023-01 .. 2025-12): read the L2A Scene Classification Layer
    (SCL, 20 m) inside the AOI only, and count a date as *usable* when
    >= 90 % of AOI pixels are valid and not cloud / shadow / cirrus.

Source: Element 84 Earth Search STAC, collection `sentinel-2-c1-l2a` (public COGs).

Usage:  .venv/bin/python -I research/s2_availability.py
Output: research/outputs/s2_availability_{catalogue,pixel}.csv, s2_availability_summary.md
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import pystac_client
import rasterio
from rasterio.warp import transform_bounds
from rasterio.windows import from_bounds
from shapely.geometry import box, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT  # noqa: E402

os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("AWS_NO_SIGN_REQUEST", "YES")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "4")

STAC = "https://earth-search.aws.element84.com/v1"
COLL = "sentinel-2-c1-l2a"
# ~3 x 3 km AOIs (lon_min, lat_min, lon_max, lat_max). Chosen to span contexts, not as final pilot sites.
AOIS = {
    "urban_durgam_cheruvu": (78.375, 17.415, 78.405, 17.445),      # Hyderabad core, HYDRAA area
    "periurban_ameenpur": (78.300, 17.505, 78.330, 17.535),        # Sangareddy, inside HMDA, NGT case history
    "rural_mahabubnagar": (77.960, 16.730, 77.990, 16.760),        # rural tank landscape
}
BAD_SCL = {0, 1, 3, 8, 9, 10}  # nodata, saturated, cloud shadow, cloud med, cloud high, cirrus


def catalogue(client, name, bbox):
    items = client.search(collections=[COLL], bbox=bbox, datetime="2017-01-01/2026-10-31").item_collection()
    aoi = box(*bbox)
    by_date = defaultdict(list)
    for it in items:
        if shape(it.geometry).contains(aoi):
            by_date[it.datetime.date()].append(it)
    rows = []
    for d, its in by_date.items():
        best = min(its, key=lambda i: i.properties.get("eo:cloud_cover", 100))
        rows.append({"aoi": name, "date": d, "scene_cloud": best.properties.get("eo:cloud_cover"), "item": best})
    return rows


def aoi_clear_fraction(item, bbox):
    href = item.assets["scl"].href
    with rasterio.open(href) as src:
        b = transform_bounds("EPSG:4326", src.crs, *bbox)
        win = from_bounds(*b, transform=src.transform)
        arr = src.read(1, window=win, boundless=True, fill_value=0)
    n = arr.size
    return float(np.isin(arr, list(BAD_SCL), invert=True).sum()) / n if n else 0.0


def main():
    client = pystac_client.Client.open(STAC)
    cat_rows, pix_rows = [], []
    for name, bbox in AOIS.items():
        rows = catalogue(client, name, bbox)
        print(f"{name}: {len(rows)} distinct acquisition dates 2017-2026")
        for r in rows:
            cat_rows.append({k: v for k, v in r.items() if k != "item"})
        for r in sorted(rows, key=lambda x: x["date"]):
            if 2023 <= r["date"].year <= 2025:
                try:
                    cf = aoi_clear_fraction(r["item"], bbox)
                except Exception as e:  # noqa: BLE001
                    print("  read fail", r["date"], e)
                    cf = np.nan
                pix_rows.append({"aoi": name, "date": r["date"], "scene_cloud": r["scene_cloud"], "aoi_clear": cf})
        print(f"  pixel-level dates read: {sum(1 for p in pix_rows if p['aoi'] == name)}")

    cat = pd.DataFrame(cat_rows)
    cat["date"] = pd.to_datetime(cat["date"])
    cat.to_csv(OUT / "s2_availability_catalogue.csv", index=False)
    pix = pd.DataFrame(pix_rows)
    pix["date"] = pd.to_datetime(pix["date"])
    pix.to_csv(OUT / "s2_availability_pixel.csv", index=False)

    lines = ["# Sentinel-2 L2A observation cadence over test AOIs", "",
             f"Source: {STAC} collection `{COLL}`. AOIs ~3x3 km: " +
             "; ".join(f"`{k}` {v}" for k, v in AOIS.items()), ""]
    # catalogue: dates per year
    cat["year"] = cat.date.dt.year
    t = cat.groupby(["aoi", "year"]).agg(dates=("date", "nunique"),
                                         lt20=("scene_cloud", lambda s: int((s < 20).sum()))).reset_index()
    lines += ["## 1. Catalogue: distinct acquisition dates per year (and scene cloud < 20 %)", "",
              t.pivot(index="year", columns="aoi", values="dates").to_markdown(), "",
              t.pivot(index="year", columns="aoi", values="lt20").to_markdown(), ""]
    # pixel level by calendar month (2023-2025)
    pix["month"] = pix.date.dt.month
    pix["usable"] = pix.aoi_clear >= 0.9
    m = pix.groupby(["aoi", "month"]).agg(acq=("date", "count"), usable=("usable", "sum")).reset_index()
    m["usable_per_year"] = (m.usable / 3).round(1)
    m["acq_per_year"] = (m.acq / 3).round(1)
    lines += ["## 2. Pixel level (SCL inside AOI, >= 90 % clear), mean per calendar month, 2023-2025", "",
              "Acquisitions per month (avg/yr):", "",
              m.pivot(index="month", columns="aoi", values="acq_per_year").to_markdown(), "",
              "Usable (>=90 % clear) acquisitions per month (avg/yr):", "",
              m.pivot(index="month", columns="aoi", values="usable_per_year").to_markdown(), ""]
    # months with zero usable obs
    pix["ym"] = pix.date.dt.to_period("M")
    ym = pix.groupby(["aoi", "ym"]).usable.sum().reset_index()
    z = ym[ym.usable == 0].groupby("aoi").ym.apply(lambda s: ", ".join(str(x) for x in s))
    lines += ["## 3. Calendar months (2023-2025) with ZERO usable observations", ""]
    for a in AOIS:
        lines.append(f"- **{a}**: {z.get(a, 'none')}")
    # scene-level vs AOI-level agreement
    pix["scene_ok"] = pix.scene_cloud < 20
    agree = pd.crosstab(pix.scene_ok, pix.usable)
    lines += ["", "## 4. Scene-level cloud < 20 % vs AOI-level usable (all AOIs, 2023-2025)", "", agree.to_markdown(), ""]
    (OUT / "s2_availability_summary.md").write_text("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
