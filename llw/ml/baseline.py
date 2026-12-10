"""Non-learned spectral-index baseline for the land-state classes (honest comparison for the model).

Decision list per pixel (first match wins):
  1. MNDWI > t_w                                -> W
  2. NDVI >= t_wv_ndvi and MNDWI >= t_wv_mndwi  -> WV   (green canopy with wet/low-SWIR signature)
  3. NDVI >= t_v                                -> V
  4. BSI  >  t_s                                -> S
  5. otherwise                                  -> I    (low NDVI, not water, not bare-soil-like)
Two variants are reported:
  * `literature` - fixed textbook thresholds (DEFAULT_THRESHOLDS)
  * `tuned`      - thresholds grid-searched on a pixel sample of the TRAIN cells only (mIoU), then frozen
Caveat: the weak labels themselves use MNDWI/NDVI/BSI thresholds in their cleaning rules (R3-R10), which
favours the index baseline on W/WV/S; the comparison is therefore conservative for the learned model.
"""
from __future__ import annotations

import itertools

import numpy as np

from llw.ml import classes as C
from llw.ml.ard import compute_indices

DEFAULT_THRESHOLDS = {"t_w": 0.0, "t_wv_ndvi": 0.3, "t_wv_mndwi": -0.3, "t_v": 0.25, "t_s": 0.1}
GRID = {"t_w": [-0.1, 0.0, 0.1], "t_wv_ndvi": [0.3, 0.4], "t_wv_mndwi": [-0.3, -0.25, -0.2, -0.15],
        "t_v": [0.15, 0.2, 0.25, 0.3], "t_s": [0.0, 0.05, 0.1, 0.15, 0.2]}


def classify_indices(mndwi: np.ndarray, ndvi: np.ndarray, bsi: np.ndarray, th: dict, trained: list[int]) -> np.ndarray:
    out = np.full(mndwi.shape, C.I, np.uint8)
    out[bsi > th["t_s"]] = C.S
    out[ndvi >= th["t_v"]] = C.V
    if C.WV in trained:
        out[(ndvi >= th["t_wv_ndvi"]) & (mndwi >= th["t_wv_mndwi"])] = C.WV
    out[mndwi > th["t_w"]] = C.W
    return out


def classify_refl(refl: np.ndarray, valid: np.ndarray, th: dict | None = None, trained: list[int] | None = None) -> np.ndarray:
    """[10,H,W] reflectance -> class-id map (0 where invalid)."""
    ind = compute_indices(refl, ["MNDWI", "NDVI", "BSI"])
    cls = classify_indices(ind[0], ind[1], ind[2], th or DEFAULT_THRESHOLDS, trained or [C.W, C.WV, C.V, C.S, C.I])
    cls[~valid] = C.IGNORE
    return cls


def tune(mndwi, ndvi, bsi, ref, trained: list[int]) -> tuple[dict, float]:
    """Grid-search thresholds maximising mIoU over the trained classes on a pixel sample."""
    from llw.ml.metrics import ConfusionMeter
    best, best_m = dict(DEFAULT_THRESHOLDS), -1.0
    keys = list(GRID)
    codes = [C.load_taxonomy().code_of(i) for i in trained]
    for vals in itertools.product(*(GRID[k] for k in keys)):
        th = dict(zip(keys, vals))
        cm = ConfusionMeter(trained, codes)
        cm.update(classify_indices(mndwi, ndvi, bsi, th, trained), ref)
        m = cm.summary()["miou"] or 0.0
        if m > best_m:
            best, best_m = th, m
    return best, best_m
