"""Per-date, per-pixel land state.

Two interchangeable sources (config `mode`):

* **index** — transparent spectral rules (MNDWI/NDWI water, NDVI vegetation, NDBI/BSI built vs bare);
  aquatic vegetation (WV) is V that is historically water and still moist. Works without ML products and
  is the honest baseline to compare the ML model against.
* **ml** — argmax / max-probability of the land-state model products (``*_landstate.tif`` / ``*_prob.tif``).

Both produce class ids from ``config/classes.yaml`` (via ``llw.ml.classes``) and a confidence in [0,1]
stored as uint8 (×255). Class F (earth fill) is never produced per date: fill is detected by the change
engine as a *transition* to a bright/dry spectral signature (``bright`` flag computed here from ARD in both
modes).

Sentinel-1 gives only water / not-water (decision-level fusion, docs/05 §5.6 Q7) with a VV threshold
fitted by Otsu inside each asset's AOI, clamped to a physically plausible range.

All functions work on 1-D "packed" pixel vectors (the AOI pixels of a cell) or any same-shape arrays.
"""
from __future__ import annotations

import numpy as np

from llw.ml import classes as C

# flag bits stored per S2 date/pixel in the cache
F_VALID = 1
F_BRIGHT = 2        # bright/dry "fill-like" spectral signature
F_SCLWATER = 4

# Sentinel-1 water codes
S1_INVALID, S1_WATER, S1_DRY = 0, 1, 2

SCL_INVALID = (0, 1, 3, 8, 9, 10)
SCL_WATER = 6
S2_NEEDED = ("B02", "B03", "B04", "B08", "B11", "B12", "SCL")


def _nd(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (a - b) / (a + b)
    return np.nan_to_num(r, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def s2_features(b: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Indices and validity from raw ARD values (uint16 reflectance×10000, SCL uint8).

    MNDWI=(G−SWIR1)/(G+SWIR1) [Xu 2006]; NDWI=(G−NIR)/(G+NIR) [McFeeters 1996]; NDVI=(NIR−R)/(NIR+R);
    NDBI=(SWIR1−NIR)/(SWIR1+NIR) [Zha 2003]; BSI=((SWIR1+R)−(NIR+B))/((SWIR1+R)+(NIR+B)) [Rikimaru 2002].
    """
    scl = b["SCL"].astype(np.uint8)
    refl = {k: b[k].astype(np.float32) / 10000.0 for k in ("B02", "B03", "B04", "B08", "B11", "B12")}
    valid = ~np.isin(scl, SCL_INVALID)
    for k in refl:
        valid &= b[k] > 0
    return {
        "valid": valid,
        "scl_water": scl == SCL_WATER,
        "MNDWI": _nd(refl["B03"], refl["B11"]),
        "NDWI": _nd(refl["B03"], refl["B08"]),
        "NDVI": _nd(refl["B08"], refl["B04"]),
        "NDBI": _nd(refl["B11"], refl["B08"]),
        "BSI": _nd(refl["B11"] + refl["B04"], refl["B08"] + refl["B02"]),
        "SWIR1": refl["B11"],
    }


def bright_flag(f: dict[str, np.ndarray], ls: dict) -> np.ndarray:
    """Bright/dry bare signature typical of fresh earth fill, murram, debris, levelled ground."""
    return (f["valid"] & (f["NDVI"] < ls["fill_ndvi_max"]) & (f["BSI"] > ls["fill_bsi_min"])
            & (f["SWIR1"] > ls["fill_swir1_min"]) & (f["MNDWI"] < ls["fill_mndwi_max"]))


def pack_flags(f: dict[str, np.ndarray], ls: dict) -> np.ndarray:
    return (f["valid"].astype(np.uint8) * F_VALID
            | bright_flag(f, ls).astype(np.uint8) * F_BRIGHT
            | (f["scl_water"] & f["valid"]).astype(np.uint8) * F_SCLWATER)


def _conf_u8(margin: np.ndarray, scale: float) -> np.ndarray:
    c = 0.5 + 0.5 * np.tanh(np.abs(margin) / scale)
    return np.clip(np.round(c * 255), 0, 255).astype(np.uint8)


def index_state_raw(f: dict[str, np.ndarray], ls: dict) -> tuple[np.ndarray, np.ndarray]:
    """Index-rule state WITHOUT the WV reassignment (which needs the pixel's water history).

    Order: invalid(0) → W → V → I → S. Returns (state uint8, confidence uint8 ×255).
    Confidence is the distance of the deciding index from its threshold through tanh (index "margin").
    """
    mndwi, ndvi, ndbi, bsi = f["MNDWI"], f["NDVI"], f["NDBI"], f["BSI"]
    valid = f["valid"]
    water = ((mndwi > ls["water_mndwi_min"]) & (ndvi < ls["water_ndvi_max"])) | \
            (f["scl_water"] & (mndwi > ls["water_scl_mndwi_min"]) & (ndvi < ls["water_ndvi_max"]))
    veg = ~water & (ndvi >= ls["veg_ndvi_min"])
    built = ~water & ~veg & (ndvi < ls["built_ndvi_max"]) & (ndbi > ls["built_ndbi_min"]) \
        & (bsi < ls["built_bsi_max"]) & (mndwi < ls["built_mndwi_max"])
    state = np.full(mndwi.shape, C.S, np.uint8)
    state[built] = C.I
    state[veg] = C.V
    state[water] = C.W
    state[~valid] = C.IGNORE
    m = np.minimum(mndwi - ls["water_mndwi_min"], ls["water_ndvi_max"] - ndvi)            # W margin
    m = np.where(veg, ndvi - ls["veg_ndvi_min"], m)
    m = np.where(built, np.minimum(ls["built_bsi_max"] - bsi, ls["built_ndvi_max"] - ndvi), m)
    s_mask = (state == C.S)
    m = np.where(s_mask, np.minimum(ls["veg_ndvi_min"] - ndvi, np.maximum(bsi - ls["built_bsi_max"], 0.02)), m)
    conf = _conf_u8(m, ls["margin_scale"])
    conf[~valid] = 0
    return state, conf


def apply_wv_rule(state: np.ndarray, mndwi_i8: np.ndarray, hist_water_freq: np.ndarray, ls: dict,
                  index_scale: float) -> np.ndarray:
    """Index mode: V → WV where the pixel was historically water and is still moist.

    state, mndwi_i8: (..., N); hist_water_freq: (N,) fraction of reference obs that were W.
    """
    moist = mndwi_i8.astype(np.float32) / index_scale > ls["wv_mndwi_min"]
    wet_hist = hist_water_freq >= ls["wv_hist_water_freq_min"]
    out = state.copy()
    out[(state == C.V) & moist & wet_hist] = C.WV
    return out


def ml_state(landstate: np.ndarray, prob: np.ndarray | None, ls: dict) -> tuple[np.ndarray, np.ndarray]:
    """From ML products: landstate uint8 (N,) (0 = masked), prob uint8 (6, N) or None."""
    state = landstate.astype(np.uint8).copy()
    if prob is None:
        conf = np.where(state > 0, 200, 0).astype(np.uint8)
        return state, conf
    conf = prob.max(axis=0).astype(np.uint8)
    state[(conf.astype(np.float32) / 255.0) < ls["ml_min_prob"]] = C.IGNORE
    conf[state == C.IGNORE] = 0
    return state, conf


# ------------------------------------------------------------------ Sentinel-1
def otsu_threshold(x: np.ndarray, lo: float = -30.0, hi: float = 5.0, bins: int = 140) -> tuple[float, float]:
    """Otsu threshold of a 1-D sample; returns (threshold, separability eta in [0,1])."""
    x = x[np.isfinite(x)]
    if x.size < 2:
        return float("nan"), 0.0
    h, edges = np.histogram(np.clip(x, lo, hi), bins=bins, range=(lo, hi))
    p = h.astype(np.float64) / h.sum()
    mids = 0.5 * (edges[1:] + edges[:-1])
    w0 = np.cumsum(p)
    w1 = 1 - w0
    mu0c = np.cumsum(p * mids)
    mu_t = mu0c[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        sb = (mu_t * w0 - mu0c) ** 2 / (w0 * w1)
    sb = np.nan_to_num(sb)
    i = int(np.argmax(sb))
    var_t = float(np.sum(p * (mids - mu_t) ** 2))
    eta = float(sb[i] / var_t) if var_t > 0 else 0.0
    return float(edges[i + 1]), eta


def s1_asset_threshold(vv: np.ndarray, ls: dict) -> tuple[float, bool]:
    """Locally adaptive VV water threshold for one asset AOI on one date. Returns (thr, fitted?).

    Otsu is only trusted when the histogram is clearly bimodal: η ≥ `s1_otsu_min_separability` (a single
    Gaussian already gives η ≈ 0.64, so the default is 0.75) AND the two class means are ≥ `s1_otsu_min_sep_db`
    apart (calm water vs land is typically > 8 dB). Otherwise — e.g. a tank that is completely dry or completely
    full on that date — the global default threshold is used."""
    v = vv[np.isfinite(vv)]
    if v.size < ls["s1_otsu_min_px"]:
        return ls["s1_vv_default_db"], False
    thr, eta = otsu_threshold(v)
    if not np.isfinite(thr) or eta < ls["s1_otsu_min_separability"]:
        return ls["s1_vv_default_db"], False
    lo, hi = v[v < thr], v[v >= thr]
    if lo.size == 0 or hi.size == 0 or float(hi.mean() - lo.mean()) < ls.get("s1_otsu_min_sep_db", 6.0):
        return ls["s1_vv_default_db"], False
    thr = float(np.clip(thr, ls["s1_vv_min_db"], ls["s1_vv_max_db"]))
    share = float(np.mean(v < thr))
    if share < 0.02 or share > 0.98:
        return ls["s1_vv_default_db"], False
    return thr, True


def s1_water(vv: np.ndarray, thr: np.ndarray) -> np.ndarray:
    """Water code per pixel: 0 invalid (NaN), 1 water (VV < thr), 2 not water."""
    out = np.full(vv.shape, S1_DRY, np.uint8)
    out[vv < thr] = S1_WATER
    out[~np.isfinite(vv)] = S1_INVALID
    return out


def s1_wv_hint(code: np.ndarray, vh_db: np.ndarray, hist_wet: np.ndarray, ls: dict) -> np.ndarray:
    """S1 'not water' over a historically wet pixel with high VH (volume scattering) → likely aquatic
    vegetation, so it must NOT count as dry-bed evidence."""
    return (code == S1_DRY) & hist_wet & np.isfinite(vh_db) & (vh_db > ls["s1_wv_vh_min_db"])


def fuse_wet(s2_state: np.ndarray, s1_code: np.ndarray | None) -> tuple[np.ndarray, np.ndarray]:
    """Decision-level fusion for one date: S2 where valid, else S1 water/not-water.

    Returns (valid bool, wet bool) — wet = W or WV (hydrologically water)."""
    v2 = s2_state != C.IGNORE
    wet = (s2_state == C.W) | (s2_state == C.WV)
    if s1_code is None:
        return v2, wet
    use1 = ~v2 & (s1_code != S1_INVALID)
    return v2 | use1, np.where(use1, s1_code == S1_WATER, wet)
