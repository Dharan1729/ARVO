"""Synthetic S2 ARD + labels on a small fake cell, for tests and pipeline dry-runs (no network, no real ARD).

Each class gets a typical surface-reflectance spectrum (B02..B12) plus noise; random rectangles of classes
form the scene; a random 'cloud' blob gets SCL=9. Files follow CONTRACTS §3/§4 exactly.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine

from llw.grid import Cell
from llw.ml import classes as C
from llw.ml.ard import S2_BANDS

SPECTRA = {  # reflectance, S2_BANDS order
    C.W: [0.06, 0.05, 0.04, 0.035, 0.03, 0.025, 0.02, 0.02, 0.01, 0.008],
    C.WV: [0.04, 0.07, 0.04, 0.10, 0.20, 0.25, 0.30, 0.30, 0.12, 0.06],
    C.V: [0.04, 0.07, 0.05, 0.12, 0.25, 0.30, 0.35, 0.36, 0.22, 0.12],
    C.S: [0.10, 0.13, 0.17, 0.19, 0.21, 0.22, 0.23, 0.24, 0.32, 0.28],
    C.I: [0.12, 0.13, 0.14, 0.15, 0.16, 0.16, 0.17, 0.17, 0.22, 0.20],
}


def fake_cell(cell_id: str = "T01", size: int = 160) -> Cell:
    return Cell(cell_id, "synthetic", "test", (78.0, 17.0, 78.01, 17.01), "EPSG:32644",
                Affine(10, 0, 200000, 0, -10, 1900000), size, size)


def scene_labels(size: int, rng: np.random.Generator, n_rect: int = 14) -> np.ndarray:
    lab = np.full((size, size), C.V, np.uint8)
    for _ in range(n_rect):
        cid = rng.choice([C.W, C.WV, C.S, C.I, C.W])
        h, w = rng.integers(size // 10, size // 3, 2)
        r, c = rng.integers(0, size - h), rng.integers(0, size - w)
        lab[r:r + h, c:c + w] = cid
    return lab


def write_ard(path: Path, cell: Cell, lab: np.ndarray, rng: np.random.Generator, cloud: bool = True) -> None:
    H, W = lab.shape
    refl = np.zeros((10, H, W), np.float32)
    for cid, sp in SPECTRA.items():
        m = lab == cid
        refl[:, m] = np.asarray(sp, np.float32)[:, None]
    refl *= rng.uniform(0.9, 1.1)
    refl += rng.normal(0, 0.005, refl.shape).astype(np.float32)
    dn = np.clip(refl * 10000, 1, 65535).astype(np.uint16)
    scl = np.where(lab == C.W, 6, np.where(lab == C.V, 4, 5)).astype(np.uint16)
    if cloud:
        r, c = rng.integers(0, H - H // 4), rng.integers(0, W - W // 4)
        scl[r:r + H // 5, c:c + W // 5] = 9
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", width=W, height=H, count=11, dtype="uint16", nodata=0,
                       crs=cell.crs, transform=cell.transform, tiled=True, blockxsize=64, blockysize=64,
                       compress="deflate") as dst:
        dst.write(np.concatenate([dn, scl[None]], 0))
        dst.descriptions = tuple(S2_BANDS + ["SCL"])


def make_synthetic_cell(data_dir: Path, cell: Cell, n_dates: int = 3, seed: int = 0, year: int = 2021,
                        suffix: str = "s2_2021") -> np.ndarray:
    """Write n_dates ARD files + per-date label files (labels = truth with cloud -> 0). Returns truth."""
    rng = np.random.default_rng(seed)
    lab = scene_labels(cell.height, rng)
    for k in range(n_dates):
        d = (date(year, 1, 5) + timedelta(days=37 * k)).isoformat()
        ard = data_dir / "ard" / cell.cell_id / "s2" / f"{d}.tif"
        write_ard(ard, cell, lab, rng)
        with rasterio.open(ard) as s:
            scl = s.read(11)
        y = np.where(np.isin(scl, (0, 1, 3, 8, 9, 10)), 0, lab).astype(np.uint8)
        lp = data_dir / "labels" / cell.cell_id / suffix / f"{d}_label.tif"
        lp.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(lp, "w", driver="GTiff", width=cell.width, height=cell.height, count=1, dtype="uint8",
                           crs=cell.crs, transform=cell.transform) as dst:
            dst.write(y, 1)
    return lab
