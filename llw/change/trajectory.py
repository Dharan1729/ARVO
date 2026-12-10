"""CCDC-lite per-pixel trajectory break detection (vectorised numpy).

Model (per pixel, per index y ∈ {MNDWI, NDVI, NDBI}), fitted on clear reference-period observations:

    ŷ(t) = a0 [+ a1·t] + Σ_{k=1..K} (b_k cos(2πkt/365.25) + c_k sin(2πkt/365.25))      K = 2 (annual + semi-annual)

RMSE of the fit (floored) is the noise scale. In the monitoring period a **break** is declared at the first
run of `k_consecutive` valid observations whose residuals exceed `n_rmse`·RMSE with the same sign
(Zhu & Woodcock 2014, simplified: no model re-initialisation, single break). Because the seasonal cycle is
in the model, a normal seasonal drawdown does not produce residuals; a permanent change does.

Used as *corroboration* of rule-based candidates (confidence boost), not as an alert source on its own.
Weighted least squares per pixel is done with batched normal equations (X'WX)β = X'Wy with a small ridge.
"""
from __future__ import annotations

from datetime import date

import numpy as np


def design(ordinals: np.ndarray, harmonics: int, trend: bool, t0: int) -> np.ndarray:
    t = (ordinals - t0).astype(np.float64)
    cols = [np.ones_like(t)]
    if trend:
        cols.append(t / 365.25)
    for k in range(1, harmonics + 1):
        w = 2 * np.pi * k * t / 365.25
        cols += [np.cos(w), np.sin(w)]
    return np.stack(cols, axis=1).astype(np.float32)          # (T, p)


def fit(y: np.ndarray, w: np.ndarray, X: np.ndarray, ridge: float, min_obs: int, rmse_floor: float
        ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """y, w: (T, n) float32 values and 0/1 weights; X: (T, p). Returns coef (n,p), rmse (n,), nobs (n,)."""
    p = X.shape[1]
    T = X.shape[0]
    XX = (X[:, :, None] * X[:, None, :]).reshape(T, p * p)     # (T, p²)
    A = (w.T @ XX).reshape(-1, p, p) + ridge * np.eye(p, dtype=np.float32)[None]
    b = (w * y).T @ X                                           # (n, p)
    nobs = w.sum(axis=0)
    ok = nobs >= max(min_obs, p + 1)
    coef = np.zeros((y.shape[1], p), np.float32)
    if ok.any():
        coef[ok] = np.linalg.solve(A[ok], b[ok][..., None])[..., 0]
    pred = X @ coef.T                                           # (T, n)
    res = (y - pred) * w
    dof = np.maximum(nobs - p, 1)
    rmse = np.sqrt((res ** 2).sum(axis=0) / dof)
    rmse = np.maximum(rmse, rmse_floor).astype(np.float32)
    rmse[~ok] = np.nan
    return coef, rmse, nobs.astype(np.int32)


def scan_breaks(y: np.ndarray, valid: np.ndarray, pred: np.ndarray, rmse: np.ndarray, monitor: np.ndarray,
                k: int, n_rmse: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """First run of k same-sign exceedances in monitoring rows.

    Returns (start_idx, confirm_idx, sign) per pixel; −1 / 0 where no break."""
    T, n = y.shape
    run = np.zeros(n, np.int32)
    sign = np.zeros(n, np.int8)
    start = np.full(n, -1, np.int32)
    cur_start = np.full(n, -1, np.int32)
    confirm = np.full(n, -1, np.int32)
    out_sign = np.zeros(n, np.int8)
    thr = n_rmse * np.nan_to_num(rmse, nan=np.inf)
    for t in np.flatnonzero(monitor):
        v = valid[t] & (confirm < 0)
        if not v.any():
            continue
        r = y[t] - pred[t]
        ex = np.abs(r) > thr
        s = np.sign(r).astype(np.int8)
        cont = v & ex & (run > 0) & (s == sign)
        new = v & ex & ~cont
        stop = v & ~ex
        run[cont] += 1
        run[new] = 1
        sign[new] = s[new]
        cur_start[new] = t
        run[stop] = 0
        hit = v & (run >= k) & (confirm < 0)
        confirm[hit] = t
        start[hit] = cur_start[hit]
        out_sign[hit] = sign[hit]
    return start, confirm, out_sign


def detect_breaks(stacks: dict[str, np.ndarray], valid_rows, dates: list[date], ref_mask: np.ndarray,
                  monitor_mask: np.ndarray, cfg: dict, scale: float) -> dict[str, np.ndarray]:
    """Run fit + scan for each index, chunked over pixels.

    stacks: name → (T, N) int8 memmap; valid_rows: (T, N) bool-like memmap/array (state != 0).
    Returns per-pixel arrays: confirm_ord (int32 date ordinal of break confirmation, 0 = none),
    start_ord, n_ref_obs, and per-index sign.
    """
    T = len(dates)
    N = next(iter(stacks.values())).shape[1] if stacks else 0
    ords = np.array([d.toordinal() for d in dates], np.int64)
    out = {"confirm_ord": np.zeros(N, np.int32), "start_ord": np.zeros(N, np.int32),
           "n_ref_obs": np.zeros(N, np.int16)}
    if T == 0 or N == 0 or not ref_mask.any():
        return out
    X = design(ords, int(cfg["harmonics"]), bool(cfg["trend"]), int(ords[ref_mask][0]))
    Xr = X[ref_mask]
    chunk = int(cfg["chunk_px"])
    ref_rows = np.flatnonzero(ref_mask)
    for name in cfg["indices"]:
        out[f"sign_{name}"] = np.zeros(N, np.int8)
    for c0 in range(0, N, chunk):
        c1 = min(N, c0 + chunk)
        val = np.asarray(valid_rows[:, c0:c1])
        best_conf = np.full(c1 - c0, np.iinfo(np.int32).max, np.int64)
        best_start = np.zeros(c1 - c0, np.int64)
        for name in cfg["indices"]:
            y = np.asarray(stacks[name][:, c0:c1]).astype(np.float32) / scale
            w = val[ref_rows].astype(np.float32)
            coef, rmse, nobs = fit(y[ref_rows], w, Xr, float(cfg["ridge"]), int(cfg["min_obs"]),
                                   float(cfg["rmse_floor"]))
            out["n_ref_obs"][c0:c1] = np.maximum(out["n_ref_obs"][c0:c1], nobs.astype(np.int16))
            pred = X @ coef.T
            st, cf, sg = scan_breaks(y, val, pred, rmse, monitor_mask, int(cfg["k_consecutive"]),
                                     float(cfg["n_rmse"]))
            hit = cf >= 0
            out[f"sign_{name}"][c0:c1][hit] = sg[hit]
            co = np.where(hit, ords[np.clip(cf, 0, T - 1)], np.iinfo(np.int32).max)
            better = co < best_conf
            best_conf = np.where(better, co, best_conf)
            best_start = np.where(better, ords[np.clip(st, 0, T - 1)], best_start)
        has = best_conf < np.iinfo(np.int32).max
        out["confirm_ord"][c0:c1] = np.where(has, best_conf, 0).astype(np.int32)
        out["start_ord"][c0:c1] = np.where(has, best_start, 0).astype(np.int32)
    return out
