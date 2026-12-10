"""Reliability / calibration of v1 softmax probabilities, against weak labels (NOT ground truth).

Inputs are written by `python -m llw.eval.temporal run`: per cell-year reliability bins (exact, all pixels) in
data/eval/temporal/temporal_results.json and per-pixel probability subsamples calib_samples_*.npz (product
probabilities, uint8/255 - exactly what the change engine thresholds with landstate.ml_min_prob).

Reports, for the test cell C01 (2021) and every other cell-year:
  * top-label ECE (20 equal-width bins), MCE, mean confidence vs agreement
  * coverage and agreement of pixels above ml_min_prob candidates (0.40, 0.55, 0.70, 0.90)
  * class-wise reliability for predicted class (esp. I, which drives BUILT)
  * temperature scaling fitted on val C04 2021 (p_T ~ p^(1/T), equivalent to logits/T up to quantisation),
    applied to test C01 2021 - does a single scalar fix the miscalibration?

  python -m llw.eval.calibration
"""
from __future__ import annotations

import json

import numpy as np

from llw.config import settings

CODES = ["W", "WV", "V", "S", "I"]
NB = 20


def ece_from_samples(p: np.ndarray, y: np.ndarray) -> dict:
    conf = p.max(1)
    pred = p.argmax(1)
    corr = pred == y
    b = np.clip((conf * NB).astype(int), 0, NB - 1)
    n = np.bincount(b, minlength=NB)
    sc = np.bincount(b, weights=conf, minlength=NB)
    sa = np.bincount(b, weights=corr, minlength=NB)
    m = n > 0
    ece = float(np.sum(np.abs(sa[m] - sc[m])) / n.sum())
    nll = float(-np.mean(np.log(np.clip(p[np.arange(len(y)), y], 1e-6, 1))))
    return {"ece": ece, "nll": nll, "agreement": float(corr.mean()), "mean_conf": float(conf.mean()), "n": int(len(y))}


def temp_scale(p: np.ndarray, T: float) -> np.ndarray:
    lp = np.log(np.clip(p, 0.5 / 255, 1)) / T
    lp -= lp.max(1, keepdims=True)
    e = np.exp(lp)
    return e / e.sum(1, keepdims=True)


def fit_T(p: np.ndarray, y: np.ndarray) -> float:
    grid = np.exp(np.linspace(np.log(0.3), np.log(5), 120))
    nll = [-np.mean(np.log(np.clip(temp_scale(p, t)[np.arange(len(y)), y], 1e-6, 1))) for t in grid]
    return float(grid[int(np.argmin(nll))])


def classwise(p: np.ndarray, y: np.ndarray) -> dict:
    out = {}
    conf, pred = p.max(1), p.argmax(1)
    for k, c in enumerate(CODES):
        m = pred == k
        if m.sum() < 50:
            continue
        rows = []
        for lo, hi in ((0.0, 0.55), (0.55, 0.7), (0.7, 0.9), (0.9, 1.01)):
            mm = m & (conf >= lo) & (conf < hi)
            if mm.sum():
                rows.append({"conf_bin": f"{lo:.2f}-{min(hi, 1):.2f}", "n": int(mm.sum()),
                             "mean_conf": float(conf[mm].mean()), "agreement": float((y[mm] == k).mean())})
        out[c] = {"n_pred": int(m.sum()), "agreement": float((y[m] == k).mean()),
                  "mean_conf": float(conf[m].mean()), "bins": rows}
    return out


def main():
    d = settings().data_dir / "eval" / "temporal"
    res = json.loads((d / "temporal_results.json").read_text())
    out = {"per_cell_year": {}}
    for cell, yrs in res.items():
        for k, r in yrs.items():
            if isinstance(r, dict) and r.get("calibration"):
                c = r["calibration"]
                out["per_cell_year"][f"{cell}_{k}"] = {kk: c[kk] for kk in ("ece", "mce", "mean_conf", "agreement", "n_px")}
                out["per_cell_year"][f"{cell}_{k}"]["above_threshold"] = c["above_threshold"]
    out["test_C01_2021_bins"] = res["C01"]["2021_wc2021"]["calibration"]["bins"]
    out["test_C01_2021_above_threshold"] = res["C01"]["2021_wc2021"]["calibration"]["above_threshold"]
    load = lambda cell, y: np.load(d / f"calib_samples_{cell}_{y}_wc2021.npz")  # noqa: E731
    va, te = load("C04", 2021), load("C01", 2021)
    T = fit_T(va["p"], va["y"])
    out["temperature_fit_on_val_C04_2021"] = T
    out["test_C01_2021_samples_raw"] = ece_from_samples(te["p"], te["y"])
    out["test_C01_2021_samples_temp_scaled"] = ece_from_samples(temp_scale(te["p"], T), te["y"])
    out["val_C04_2021_samples_raw"] = ece_from_samples(va["p"], va["y"])
    out["val_C04_2021_samples_temp_scaled"] = ece_from_samples(temp_scale(va["p"], T), va["y"])
    out["test_C01_2021_classwise"] = classwise(te["p"], te["y"])
    # all years pooled per cell (temporal drift of calibration), raw vs T
    drift = {}
    for f in sorted(d.glob("calib_samples_*_wc2021.npz")):
        cell, y = f.stem.split("_")[2:4]
        z = np.load(f)
        if len(z["y"]):
            drift[f"{cell}_{y}"] = {"raw": ece_from_samples(z["p"], z["y"])["ece"],
                                    "temp": ece_from_samples(temp_scale(z["p"], T), z["y"])["ece"]}
    out["sample_ece_raw_vs_temp"] = drift
    p = settings().data_dir / "eval" / "calibration_results.json"
    p.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k not in ("per_cell_year", "sample_ece_raw_vs_temp",
                                                                "test_C01_2021_bins")}, indent=1))
    print(p)


if __name__ == "__main__":
    main()
