"""Per-pixel seasonal envelope and frozen reference state (docs/04 §4.9 step 4, docs/05 §5.6 Q8).

From the reference period (default 2019-01-01..2022-12-31; if it holds < `min_ref_s2_obs` S2 dates, the
earliest `fallback_years` of data) we compute, per packed pixel:

* class counts by calendar month (12×6×N) from the final S2 land state,
* S1 water / valid counts by calendar month (monsoon months are almost S2-blind, docs/02 §2.6),
* **wet frequency by month** = (W + WV + S1 water) / (S2 valid + S1 valid), pooled over m±1 where a month
  has < `min_month_obs` observations; `hist_ok[m]` marks months with enough history,
* **max-extent mask** = wet in ≥ `max_extent_freq_min` of obs in at least one month,
* bright/dry-signature frequency by month (seasonal test for the fill rule), built frequency (overall),
* **modal state** per month and overall = the reference state *frozen at monitoring start*: alerts compare
  against it (not a rolling baseline), so slow creep is not absorbed into "normal".
* CCDC-lite harmonic break detection over the whole series (trajectory.py).

Index mode also finalises the land state here: V → WV where the pixel was historically water and moist.
Outputs: ``data/baselines/{cell}/{engine_key}/baseline.npz`` (packed arrays), GeoTIFFs for inspection
(wet frequency ×12, max extent, modal state), ``assets/{asset_code}.json`` stats and `baseline` DB rows.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import rasterio
from scipy import ndimage

from llw.change import landstate as LS
from llw.change import trajectory as TR
from llw.change.config import ChangeConfig
from llw.change.io import CellCache, CellGeometry
from llw.config import settings
from llw.ml import classes as C

log = logging.getLogger("llw.change.baseline")
NCLS = 6   # class ids 1..6


@dataclass
class Baseline:
    ref_start: date
    ref_end: date
    monitor_start: date
    cls_cnt: np.ndarray        # (12, 6, N) uint16 S2 class counts (ids 1..6 → index 0..5)
    s1_valid: np.ndarray       # (12, N) uint16
    s1_wet: np.ndarray         # (12, N) uint16
    wet_freq: np.ndarray       # (12, N) float32 (pooled)
    hist_ok: np.ndarray        # (12, N) bool
    bright_freq: np.ndarray    # (12, N) float32
    built_freq: np.ndarray     # (N,) float32
    water_freq: np.ndarray     # (N,) float32  (W only, all reference obs) – WV rule
    max_extent: np.ndarray     # (N,) bool
    edge: np.ndarray           # (N,) bool shoreline band of the max extent
    modal_m: np.ndarray        # (12, N) uint8
    modal_all: np.ndarray      # (N,) uint8
    brk_confirm_ord: np.ndarray  # (N,) int32 (0 = none)
    brk_start_ord: np.ndarray    # (N,) int32
    n_ref_s2: int
    n_ref_s1: int

    def wet_hist(self, m: int, thr: float) -> np.ndarray:
        return (self.wet_freq[m] >= thr) & self.hist_ok[m]

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        d = {k: v for k, v in self.__dict__.items() if isinstance(v, np.ndarray)}
        meta = {"ref_start": self.ref_start.isoformat(), "ref_end": self.ref_end.isoformat(),
                "monitor_start": self.monitor_start.isoformat(), "n_ref_s2": self.n_ref_s2,
                "n_ref_s1": self.n_ref_s1}
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, meta=np.array(json.dumps(meta)), **d)
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Baseline":
        z = np.load(path, allow_pickle=False)
        meta = json.loads(str(z["meta"]))
        kw = {k: z[k] for k in z.files if k != "meta"}
        return cls(ref_start=date.fromisoformat(meta["ref_start"]), ref_end=date.fromisoformat(meta["ref_end"]),
                   monitor_start=date.fromisoformat(meta["monitor_start"]), n_ref_s2=meta["n_ref_s2"],
                   n_ref_s1=meta["n_ref_s1"], **kw)


def baseline_dir(cell_id: str, engine_key: str, data_dir: Path | None = None) -> Path:
    return (data_dir or settings().data_dir) / "baselines" / cell_id / engine_key


def reference_window(s2_dates: list[date], cfg: ChangeConfig) -> tuple[date, date]:
    b = cfg["baseline"]
    rs, re_ = cfg.ref_start, cfg.ref_end
    n = sum(rs <= d <= re_ for d in s2_dates)
    if n < int(b["min_ref_s2_obs"]) and s2_dates:
        first = min(s2_dates)
        rs = first
        re_ = date(first.year + int(b["fallback_years"]), first.month, 1) - timedelta(days=1)
        log.warning("reference window %s..%s has %d S2 dates (< %s); using earliest %s years %s..%s",
                    cfg.ref_start, cfg.ref_end, n, b["min_ref_s2_obs"], b["fallback_years"], rs, re_)
    return rs, re_


def finalize_state(cache: CellCache, cfg: ChangeConfig, ref_rows: np.ndarray, chunk_t: int = 32) -> dict:
    """Write final `s2_state_{mode}` (+ `s2_conf_ml`) stacks. Returns stats."""
    ls = cfg["landstate"]
    scale = float(cache.meta["index_scale"])
    raw = cache.arr("s2_state_index_raw")
    T, N = raw.shape
    # historic W frequency (all reference obs) for the WV rule
    wcnt = np.zeros(N, np.int32)
    vcnt = np.zeros(N, np.int32)
    for t in ref_rows:
        r = raw[t]
        wcnt += r == C.W
        vcnt += r != C.IGNORE
    wfreq = np.where(vcnt > 0, wcnt / np.maximum(vcnt, 1), 0).astype(np.float32)
    mndwi = cache.arr("s2_mndwi")
    out = np.lib.format.open_memmap(cache.root / "s2_state_index.npy.tmp", mode="w+", dtype=np.uint8, shape=(T, N))
    for t0 in range(0, T, chunk_t):
        t1 = min(T, t0 + chunk_t)
        out[t0:t1] = LS.apply_wv_rule(np.asarray(raw[t0:t1]), np.asarray(mndwi[t0:t1]), wfreq, ls, scale)
    out.flush()
    del out
    (cache.root / "s2_state_index.npy.tmp").replace(cache.root / "s2_state_index.npy")
    stats = {"wv_rule_hist_px": int((wfreq >= ls["wv_hist_water_freq_min"]).sum())}
    if cfg.mode == "ml":
        ml_dates = set(cache.meta.get("ml_dates", []))
        if not ml_dates:
            raise RuntimeError(f"{cache.meta.get('cell_id')}: --mode ml but no ML products in cache "
                               "(data/products/{cell}/s2/*_landstate.tif)")
        idx_state = cache.arr("s2_state_index")
        idx_conf = cache.arr("s2_conf_index")
        mst, mcf = cache.arr("s2_state_ml_raw"), cache.arr("s2_conf_ml_raw")
        st = np.lib.format.open_memmap(cache.root / "s2_state_ml.npy.tmp", mode="w+", dtype=np.uint8, shape=(T, N))
        cf = np.lib.format.open_memmap(cache.root / "s2_conf_ml.npy.tmp", mode="w+", dtype=np.uint8, shape=(T, N))
        fb = 0
        for t, d in enumerate(cache.s2_dates):
            if d.isoformat() in ml_dates:
                st[t], cf[t] = mst[t], mcf[t]
            elif ls["ml_fallback_to_index"]:
                st[t], cf[t] = idx_state[t], idx_conf[t]
                fb += 1
            # else: rows stay 0 = no observation
        st.flush(); cf.flush()
        del st, cf
        for n in ("s2_state_ml", "s2_conf_ml"):
            (cache.root / f"{n}.npy.tmp").replace(cache.root / f"{n}.npy")
        stats.update({"ml_dates": len(ml_dates), "ml_fallback_index_dates": fb})
    return stats


def _pool(cnt: np.ndarray) -> np.ndarray:
    """Sum over calendar months m-1, m, m+1 (circular) for (12, ...) arrays."""
    return cnt + np.roll(cnt, 1, axis=0) + np.roll(cnt, -1, axis=0)


def compute_baseline(geo: CellGeometry, cache: CellCache, cfg: ChangeConfig) -> tuple[Baseline, dict]:
    b = cfg["baseline"]
    ls = cfg["landstate"]
    s2d, s1d = cache.s2_dates, cache.s1_dates
    rs, re_ = reference_window(s2d, cfg)
    ms = cfg["detect"].get("monitor_start")
    monitor_start = date.fromisoformat(str(ms)) if ms else re_ + timedelta(days=1)
    ref2 = np.array([rs <= d <= re_ for d in s2d], bool)
    ref1 = np.array([rs <= d <= re_ for d in s1d], bool)
    stats = finalize_state(cache, cfg, np.flatnonzero(ref2))
    state = cache.state(cfg.mode)
    flags = cache.arr("s2_flags")
    N = geo.n
    cls_cnt = np.zeros((12, NCLS, N), np.uint16)
    bright = np.zeros((12, N), np.uint16)
    s2_valid_by_date: dict[date, np.ndarray] = {}
    s2set = set()
    for t in np.flatnonzero(ref2):
        m = s2d[t].month - 1
        st = np.asarray(state[t])
        for k in range(1, NCLS + 1):
            cls_cnt[m, k - 1] += st == k
        bright[m] += ((np.asarray(flags[t]) & LS.F_BRIGHT) > 0) & (st != C.IGNORE)
        s2set.add(s2d[t])
        if s1d:
            s2_valid_by_date[s2d[t]] = st != C.IGNORE
    s2_valid_m = cls_cnt.sum(axis=1)
    wv_any = (cls_cnt[:, C.W - 1].sum(0) + cls_cnt[:, C.WV - 1].sum(0)) / np.maximum(s2_valid_m.sum(0), 1)
    s1_valid = np.zeros((12, N), np.uint16)
    s1_wet = np.zeros((12, N), np.uint16)
    if s1d:
        code = cache.arr("s1_code")
        vh = cache.arr("s1_vh")
        hist_wetish = wv_any >= ls["wv_hist_water_freq_min"]
        for t in np.flatnonzero(ref1):
            m = s1d[t].month - 1
            c = np.asarray(code[t])
            v = c != LS.S1_INVALID
            if s1d[t] in s2set:                       # fusion: S2 wins where it is valid that day
                v &= ~s2_valid_by_date[s1d[t]]
            vhd = np.asarray(vh[t]).astype(np.float32) / 100.0
            vhd[np.asarray(vh[t]) == np.iinfo(np.int16).min] = np.nan
            wet = (c == LS.S1_WATER) | LS.s1_wv_hint(c, vhd, hist_wetish, ls)
            s1_valid[m] += v
            s1_wet[m] += v & wet
    wet_m = cls_cnt[:, C.W - 1].astype(np.int32) + cls_cnt[:, C.WV - 1] + s1_wet
    val_m = s2_valid_m.astype(np.int32) + s1_valid
    minm = int(b["min_month_obs"])
    pw, pv = _pool(wet_m), _pool(val_m)
    use_pool = val_m < minm
    wet_eff = np.where(use_pool, pw, wet_m)
    val_eff = np.where(use_pool, pv, val_m)
    hist_ok = val_eff >= minm
    wet_freq = np.where(val_eff > 0, wet_eff / np.maximum(val_eff, 1), 0).astype(np.float32)
    s2v_eff = np.where(s2_valid_m < minm, _pool(s2_valid_m.astype(np.int32)), s2_valid_m)
    br_eff = np.where(s2_valid_m < minm, _pool(bright.astype(np.int32)), bright)
    bright_freq = np.where(s2v_eff > 0, br_eff / np.maximum(s2v_eff, 1), 0).astype(np.float32)
    tot = s2_valid_m.sum(0)
    built_freq = (cls_cnt[:, C.I - 1].sum(0) / np.maximum(tot, 1)).astype(np.float32)
    water_freq = (cls_cnt[:, C.W - 1].sum(0) / np.maximum(tot, 1)).astype(np.float32)
    max_extent = ((wet_freq >= float(b["max_extent_freq_min"])) & hist_ok).any(axis=0)
    modal_m = np.where(s2_valid_m > 0, cls_cnt.argmax(axis=1) + 1, 0).astype(np.uint8)
    modal_all = np.where(tot > 0, cls_cnt.sum(0).argmax(axis=0) + 1, 0).astype(np.uint8)
    # shoreline band of the max extent (misregistration-prone edge)
    me2 = geo.to_2d(max_extent.astype(np.uint8)).astype(bool)
    e = int(b["edge_band_px"])
    st3 = np.ones((3, 3), bool)
    edge2 = (ndimage.binary_dilation(me2, st3, iterations=e) & ~ndimage.binary_erosion(me2, st3, iterations=e)) \
        if e > 0 else np.zeros_like(me2)
    edge = geo.from_2d(edge2)
    # trajectory breaks
    tcfg = cfg["trajectory"]
    brk = {"confirm_ord": np.zeros(N, np.int32), "start_ord": np.zeros(N, np.int32)}
    if tcfg["enabled"] and ref2.sum() >= int(tcfg["min_obs"]):
        names = {"MNDWI": "s2_mndwi", "NDVI": "s2_ndvi", "NDBI": "s2_ndbi"}
        stacks = {n: cache.arr(names[n]) for n in tcfg["indices"]}
        valid_rows = _ValidView(state)
        monitor = np.array([d >= monitor_start for d in s2d], bool)
        brk = TR.detect_breaks(stacks, valid_rows, s2d, ref2, monitor, tcfg, float(cache.meta["index_scale"]))
        stats["trajectory_break_px"] = int((brk["confirm_ord"] > 0).sum())
    bl = Baseline(rs, re_, monitor_start, cls_cnt, s1_valid, s1_wet, wet_freq, hist_ok, bright_freq, built_freq,
                  water_freq, max_extent, edge, modal_m, modal_all, brk["confirm_ord"], brk["start_ord"],
                  int(ref2.sum()), int(ref1.sum()))
    stats.update({"ref_start": rs.isoformat(), "ref_end": re_.isoformat(), "monitor_start": monitor_start.isoformat(),
                  "n_ref_s2": int(ref2.sum()), "n_ref_s1": int(ref1.sum()), "max_extent_px": int(max_extent.sum()),
                  "hist_ok_share_by_month": [round(float(hist_ok[m].mean()), 3) for m in range(12)]})
    return bl, stats


class _ValidView:
    """Lazy (T, N) boolean view `state != 0` over a memmap, sliced by columns."""

    def __init__(self, state):
        self.state = state

    def __getitem__(self, key):
        return np.asarray(self.state[key]) != C.IGNORE


# ------------------------------------------------------------------ outputs
def write_rasters(geo: CellGeometry, bl: Baseline, out: Path) -> dict[str, str]:
    cell = geo.cell
    prof = dict(driver="GTiff", width=cell.width, height=cell.height, crs=cell.crs, transform=cell.transform,
                tiled=True, blockxsize=256, blockysize=256, compress="deflate")
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    wf = np.full((12, cell.height, cell.width), 255, np.uint8)
    for m in range(12):
        v = np.where(bl.hist_ok[m], np.round(bl.wet_freq[m] * 200), 255).astype(np.uint8)
        wf[m] = geo.to_2d(v, fill=255)
    p = out / "wet_freq_month.tif"
    with rasterio.open(p, "w", count=12, dtype="uint8", nodata=255, **prof) as dst:
        dst.write(wf)
        for m in range(12):
            dst.set_band_description(m + 1, f"wet_freq_x200_month{m + 1:02d}")
        dst.update_tags(scale="wet frequency x200; 255 = outside AOI or insufficient history")
    paths["seasonal_envelope"] = str(p)
    p = out / "max_extent.tif"
    with rasterio.open(p, "w", count=1, dtype="uint8", nodata=255, **prof) as dst:
        dst.write(geo.to_2d(bl.max_extent.astype(np.uint8), fill=255), 1)
    paths["max_extent"] = str(p)
    p = out / "reference_state.tif"
    with rasterio.open(p, "w", count=13, dtype="uint8", nodata=0, **prof) as dst:
        dst.write(geo.to_2d(bl.modal_all), 1)
        dst.set_band_description(1, "modal_state_all")
        for m in range(12):
            dst.write(geo.to_2d(bl.modal_m[m]), m + 2)
            dst.set_band_description(m + 2, f"modal_state_month{m + 1:02d}")
    paths["reference_state"] = str(p)
    return paths


def asset_baseline_stats(geo: CellGeometry, bl: Baseline, cache: CellCache, mode: str) -> dict[str, dict]:
    """Per-asset reference statistics: max-extent area, reference class fractions, monthly wet-area envelope
    (min / median / max across reference observations with ≥ 50 % valid governing pixels)."""
    state = cache.state(mode)
    s2d = cache.s2_dates
    ref_rows = [t for t, d in enumerate(s2d) if bl.ref_start <= d <= bl.ref_end]
    out: dict[str, dict] = {}
    per_asset_wet: dict[int, list[list[float]]] = {a.index: [[] for _ in range(12)] for a in geo.assets}
    for t in ref_rows:
        st = np.asarray(state[t])
        m = s2d[t].month - 1
        for a in geo.assets:
            g = a.gov_pos
            if g.size == 0:
                continue
            s = st[g]
            v = s != C.IGNORE
            if v.mean() < 0.5:
                continue
            per_asset_wet[a.index][m].append(float(((s == C.W) | (s == C.WV)).sum() / v.sum()))
    for a in geo.assets:
        g = a.gov_pos
        if g.size == 0:
            out[a.info.asset_code] = {"pixels": 0}
            continue
        counts = bl.cls_cnt[:, :, g].sum(axis=(0, 2)).astype(float)
        tot = counts.sum()
        frac = {C.load_taxonomy().code_of(k + 1): round(counts[k] / tot, 4) for k in range(NCLS)} if tot else {}
        env = []
        for m in range(12):
            w = per_asset_wet[a.index][m]
            env.append({"month": m + 1, "n": len(w),
                        "min": round(min(w), 4) if w else None, "median": round(float(np.median(w)), 4) if w else None,
                        "max": round(max(w), 4) if w else None})
        out[a.info.asset_code] = {
            "governing_px": int(g.size), "governing_area_m2": round(a.gov_area_m2, 1),
            "max_extent_m2_in_aoi": float(bl.max_extent[a.aoi_pos].sum() * 100.0),
            "max_extent_m2_in_governing": float(bl.max_extent[g].sum() * 100.0),
            "reference_class_fractions": frac, "wet_fraction_envelope_by_month": env,
            "hist_ok_share_by_month": [round(float(bl.hist_ok[m, g].mean()), 3) for m in range(12)],
            "uncertainty_band_px": a.band_px, "buffer_derived_by_engine": a.buffer_derived_by_engine,
            "asset_coverage": round(a.coverage, 4), "aoi_coverage": round(a.aoi_coverage, 4),
            "partially_covered": a.partial,
            "governing_btype": a.info.governing_btype, "buffer_btype": a.info.buffer_btype,
        }
    return out
