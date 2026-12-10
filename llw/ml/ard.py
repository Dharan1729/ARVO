"""Reading Sentinel-2 ARD (docs/dev/CONTRACTS.md §4) and computing spectral indices."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import numpy as np
import rasterio

from llw.config import settings

S2_BANDS = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"]
SCL_INVALID = (0, 1, 3, 8, 9, 10)        # nodata, saturated, cloud shadow, cloud med/high, cirrus
SCL_WATER = 6
INDEX_NAMES = ("NDWI", "MNDWI", "NDVI", "NDBI", "BSI")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.tif$")


def s2_dir(cell_id: str, root: Path | None = None) -> Path:
    return (root or settings().data_dir / "ard") / cell_id / "s2"


def list_s2_dates(cell_id: str, start: date | None = None, end: date | None = None,
                  root: Path | None = None) -> list[tuple[date, Path]]:
    d = s2_dir(cell_id, root)
    out = []
    if not d.exists():
        return out
    for p in sorted(d.iterdir()):
        m = _DATE_RE.match(p.name)
        if not m:
            continue
        dt = date.fromisoformat(m.group(1))
        if (start and dt < start) or (end and dt > end):
            continue
        out.append((dt, p))
    return out


def read_s2(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (refl float32 [10,H,W] in reflectance units 0..1+, scl uint8 [H,W], valid bool [H,W])."""
    with rasterio.open(path) as src:
        a = src.read()
    refl = a[:10].astype(np.float32) / 10000.0
    scl = a[10].astype(np.uint8)
    valid = ~np.isin(scl, SCL_INVALID) & np.all(a[:10] > 0, axis=0)
    return refl, scl, valid


def _nd(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (a - b) / (a + b)
    return np.nan_to_num(r, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def compute_indices(refl: np.ndarray, names=INDEX_NAMES) -> np.ndarray:
    """Normalised-difference indices from a [10,H,W] reflectance stack (S2_BANDS order).

    NDWI  = (G - NIR)/(G + NIR)              McFeeters 1996
    MNDWI = (G - SWIR1)/(G + SWIR1)          Xu 2006
    NDVI  = (NIR - R)/(NIR + R)
    NDBI  = (SWIR1 - NIR)/(SWIR1 + NIR)      Zha 2003
    BSI   = ((SWIR1+R) - (NIR+B))/((SWIR1+R) + (NIR+B))   Rikimaru 2002
    """
    b = {n: refl[i] for i, n in enumerate(S2_BANDS)}
    f = {
        "NDWI": lambda: _nd(b["B03"], b["B08"]),
        "MNDWI": lambda: _nd(b["B03"], b["B11"]),
        "NDVI": lambda: _nd(b["B08"], b["B04"]),
        "NDBI": lambda: _nd(b["B11"], b["B08"]),
        "BSI": lambda: _nd(b["B11"] + b["B04"], b["B08"] + b["B02"]),
    }
    return np.stack([f[n]() for n in names]) if names else np.zeros((0,) + refl.shape[1:], np.float32)


def build_input(refl: np.ndarray, bands: list[str], indices: list[str]) -> np.ndarray:
    """Select bands (by name) and append indices -> float32 [C,H,W] (un-normalised)."""
    sel = refl[[S2_BANDS.index(n) for n in bands]]
    if indices:
        sel = np.concatenate([sel, compute_indices(refl, indices)], axis=0)
    return sel.astype(np.float32)
