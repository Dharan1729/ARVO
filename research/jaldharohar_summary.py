"""Summarise Jal Dharohar (1st Waterbody Census, 2018-19, released 2023) Telangana KMLs.

Download (OpenCity mirror of India-WRIS data) into research/outputs/raw/jaldharohar/ first:
  Telangana Water Census Map 2023 - Part 1 / Part 2 (see docs/02 for URLs).
Usage: .venv/bin/python -I research/jaldharohar_summary.py
"""
import sys
from pathlib import Path
import geopandas as gpd, pandas as pd
D = Path(__file__).resolve().parent / "outputs"
g = pd.concat([gpd.read_file(D / f"raw/jaldharohar/tg_part{i}.kml") for i in (1, 2)], ignore_index=True)
TYPES = {"01": "Pond", "02": "Tank", "03": "Lake", "04": "Reservoir",
         "05": "Water conservation scheme / percolation tank / check dam", "06": "Other"}
L = ["# Jal Dharohar (Waterbody Census 2018-19) — Telangana extract", "",
     f"- Features: {len(g)} (geometry: {', '.join(f'{k}={v}' for k, v in g.geom_type.value_counts().items())})",
     f"- Distinct unique_id: {g.unique_id.nunique()}; districts (census-era names): {g.district.nunique()}",
     f"- Enumeration date range: {pd.to_datetime(g.enumeration_date, unit='ms').min().date()} → "
     f"{pd.to_datetime(g.enumeration_date, unit='ms').max().date()}",
     f"- khasra_number (survey no.) blank: {100 * g.khasra_number.astype(str).str.strip().isin(['', 'None', 'nan', 'NA', '0']).mean():.1f} %",
     ""]
for c, m in [("water_body_type", TYPES), ("water_body_ownership", None), ("waterbody_encroached", None),
             ("rural_or_urban", None), ("water_body_nature", None), ("waterbody_use_notuse", None)]:
    v = g[c].astype(str).map(m).fillna(g[c].astype(str)) if m else g[c].astype(str)
    L += [f"**{c}**", "", v.value_counts().to_frame("n").to_markdown(), ""]
enc = g[g.waterbody_encroached == "Yes"]
L += ["**Encroached = Yes, by ownership**", "", enc.water_body_ownership.value_counts().to_frame("n").to_markdown(), ""]
L += ["**water_spread_area_of_water_body** (units not stated in KML; values suggest hectares)", "",
      g.water_spread_area_of_water_body.describe().round(2).to_frame().to_markdown(), ""]
(D / "jaldharohar_summary.md").write_text("\n".join(L)); print("\n".join(L))
