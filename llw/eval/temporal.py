"""Temporal hold-out and probability calibration of the deployed land-state model (v1), from its products.

v1 (UNet++ EffNet-B2) was trained on 2021 dates only. Its products for every date 2019-2026 already exist in
data/products/{cell}/s2/{date}_landstate.tif / _prob.tif (written by llw.ml.infer with v1), so this script
needs no GPU: it rebuilds weak labels for another year with exactly the llw.ml.labels rules and compares.

Weak-label construction for year Y (same code as llw.ml.labels; nothing there is modified):
  static = static_clean(map(WorldCover_src), water_frequency(Y))     # R0-R2b, with Y's own S2 water frequency
  label(date) = per_date_label(static, WorldCover_src, S2(date), ...)  # R3-R10, with Y's water frequency
  WorldCover_src = 2021 v200 for every year (labels "as if land cover were frozen at 2021"), and additionally
                   2020 v100 for Y = 2020 (the only other edition; v100 used a different algorithm).
Evaluation per date mirrors llw.ml.train.evaluate_full: dates with valid fraction < 0.3 skipped; cloud /
shadow / ignore pixels excluded; the train-tuned index baseline (thresholds from v1 metrics.json) is scored on
the same pixels as a control for label drift.

Also accumulates a reliability table (max softmax probability vs agreement with the weak label) per
cell-year, from the uint8 product probabilities the change engine actually thresholds (ml_min_prob).

  python -m llw.eval.temporal run   [--cells all] [--years 2019,2020,2021,2022,2023,2024,2025] [--wc2020]
  python -m llw.eval.temporal check  # 2021 labels rebuilt here == data/labels/*/s2_2021 (sanity check)

Everything reported is WEAK-LABEL AGREEMENT, not accuracy.
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path

import numpy as np
import rasterio

from llw.config import settings
from llw.grid import load_pilot_cells
from llw.ml import baseline as BL
from llw.ml import classes as C
from llw.ml.ard import list_s2_dates, read_s2
from llw.ml.labels import (fetch_worldcover, load_label_cfg, map_worldcover, per_date_label, static_clean,
                           water_frequency)
from llw.ml.metrics import ConfusionMeter

log = logging.getLogger("llw.eval.temporal")
IDS = [C.W, C.WV, C.V, C.S, C.I]
CODES = ["W", "WV", "V", "S", "I"]
NBINS = 20
MODEL_DIR = Path("models/unetpp_effb2_s2/v1")
WC2020_URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v100/2020/map/ESA_WorldCover_10m_2020_v100_{tile}_Map.tif"


def out_dir() -> Path:
    p = settings().data_dir / "eval" / "temporal"
    p.mkdir(parents=True, exist_ok=True)
    return p


def wc_raw(cell, edition: str) -> np.ndarray:
    if edition == "2021":
        with rasterio.open(settings().data_dir / "labels" / cell.cell_id / "worldcover2021_raw.tif") as s:
            return s.read(1)
    p = out_dir() / "worldcover" / f"{cell.cell_id}_worldcover2020_raw.tif"
    if p.exists():
        with rasterio.open(p) as s:
            return s.read(1)
    cfg = {"worldcover": {"url_template": WC2020_URL}}
    arr = fetch_worldcover(cell, cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(p, "w", driver="GTiff", width=cell.width, height=cell.height, count=1, dtype="uint8",
                       crs=cell.crs, transform=cell.transform, compress="deflate", nodata=0) as d:
        d.write(arr, 1)
    return arr


class Calib:
    """Reliability accumulator: max-prob bins -> n, sum(conf), sum(correct); plus NLL-ready samples."""

    def __init__(self):
        self.n = np.zeros(NBINS, np.int64)
        self.conf = np.zeros(NBINS)
        self.corr = np.zeros(NBINS)
        self.thr = {t: [0, 0] for t in (0.40, 0.55, 0.70, 0.90)}   # [n_above, correct_above]
        self.sample_p: list[np.ndarray] = []                       # [N,5] probs (subsample, for temperature fit)
        self.sample_y: list[np.ndarray] = []

    def update(self, probs5: np.ndarray, pred: np.ndarray, ref: np.ndarray, rng, keep: int = 4000):
        m = ref > 0
        if not m.any():
            return
        p = probs5[:, m].T.astype(np.float32) / 255.0       # [N,5]
        conf = p.max(1)
        corr = pred[m] == ref[m]
        b = np.clip((conf * NBINS).astype(int), 0, NBINS - 1)
        self.n += np.bincount(b, minlength=NBINS)
        self.conf += np.bincount(b, weights=conf, minlength=NBINS)
        self.corr += np.bincount(b, weights=corr, minlength=NBINS)
        for t in self.thr:
            a = conf >= t
            self.thr[t][0] += int(a.sum())
            self.thr[t][1] += int((a & corr).sum())
        k = rng.choice(p.shape[0], min(keep, p.shape[0]), replace=False)
        y = np.searchsorted(IDS, ref[m][k])
        self.sample_p.append(p[k])
        self.sample_y.append(y)

    def summary(self) -> dict:
        N = int(self.n.sum())
        if N == 0:
            return {}
        rows, ece, mce = [], 0.0, 0.0
        for i in range(NBINS):
            if self.n[i] == 0:
                continue
            c, a = self.conf[i] / self.n[i], self.corr[i] / self.n[i]
            ece += self.n[i] / N * abs(a - c)
            mce = max(mce, abs(a - c))
            rows.append({"bin": f"{i / NBINS:.2f}-{(i + 1) / NBINS:.2f}", "n": int(self.n[i]), "share": self.n[i] / N,
                         "mean_conf": c, "agreement": a, "gap": a - c})
        return {"n_px": N, "ece": ece, "mce": mce, "mean_conf": float(self.conf.sum() / N),
                "agreement": float(self.corr.sum() / N), "bins": rows,
                "above_threshold": {str(t): {"coverage": v[0] / N, "agreement": v[1] / max(v[0], 1)}
                                    for t, v in self.thr.items()}}


def run_cell_year(cell, year: int, edition: str, cc: dict, th_tuned: dict, rng, stable_mask=None) -> dict:
    freq, ncl, dates = water_frequency(cell.cell_id, year, cc)
    if freq is None:
        return {}
    wc = wc_raw(cell, edition)
    static, _ = static_clean(map_worldcover(wc, load_label_cfg()["worldcover"]["mapping"]), freq, ncl, cc)
    pdir = settings().data_dir / "products" / cell.cell_id / "s2"
    meters = {"model": ConfusionMeter(IDS, CODES), "baseline_tuned": ConfusionMeter(IDS, CODES)}
    if stable_mask is not None:
        meters["model_wc_stable"] = ConfusionMeter(IDS, CODES)
        meters["baseline_tuned_wc_stable"] = ConfusionMeter(IDS, CODES)
    cal = Calib()
    n_used = 0
    for dt, p in dates:
        lsp, prp = pdir / f"{dt.isoformat()}_landstate.tif", pdir / f"{dt.isoformat()}_prob.tif"
        if not lsp.exists():
            continue
        refl, _, valid = read_s2(p)
        if valid.mean() < 0.3:
            continue
        lab, _ = per_date_label(static, wc, refl, valid, cc, freq)
        with rasterio.open(lsp) as s:
            pred = s.read(1)
        with rasterio.open(prp) as s:
            probs = s.read([1, 2, 3, 4, 6])           # W, WV, V, S, I (band 5 = untrained F)
        n_used += 1
        base = BL.classify_refl(refl, valid, th_tuned, IDS)
        meters["model"].update(pred, lab)
        meters["baseline_tuned"].update(base, lab)
        if stable_mask is not None:
            ls = np.where(stable_mask, lab, 0)
            meters["model_wc_stable"].update(pred, ls)
            meters["baseline_tuned_wc_stable"].update(base, ls)
        cal.update(probs, pred, lab, rng)
    res = {k: m.summary() for k, m in meters.items()}
    res["n_dates"] = n_used
    res["calibration"] = cal.summary()
    np.savez_compressed(out_dir() / f"calib_samples_{cell.cell_id}_{year}_wc{edition}.npz",
                        p=np.concatenate(cal.sample_p) if cal.sample_p else np.zeros((0, 5), np.float32),
                        y=np.concatenate(cal.sample_y) if cal.sample_y else np.zeros(0, np.int64))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "check"])
    ap.add_argument("--cells", default="all")
    ap.add_argument("--years", default="2019,2020,2021,2022,2023,2024,2025")
    ap.add_argument("--wc2020", action="store_true", help="also evaluate 2020 dates against WorldCover 2020 v100, "
                    "and report the WC2020==WC2021 'stable pixel' subset for every year")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cc = load_label_cfg()["clean"]
    cells = [c for c in load_pilot_cells() if a.cells == "all" or c.cell_id in a.cells.split(",")]
    if a.cmd == "check":
        for cell in cells:
            freq, ncl, dates = water_frequency(cell.cell_id, 2021, cc)
            wc = wc_raw(cell, "2021")
            static, _ = static_clean(map_worldcover(wc), freq, ncl, cc)
            diffs = []
            for dt, p in dates[::10]:
                lp = settings().data_dir / "labels" / cell.cell_id / "s2_2021" / f"{dt.isoformat()}_label.tif"
                refl, _, valid = read_s2(p)
                lab, _ = per_date_label(static, wc, refl, valid, cc, freq)
                with rasterio.open(lp) as s:
                    diffs.append(int((s.read(1) != lab).sum()))
            print(cell.cell_id, "pixel differences vs stored 2021 labels on sampled dates:", diffs)
        return
    mj = json.loads((settings().data_dir / MODEL_DIR / "metrics.json").read_text())
    th = mj["baseline_thresholds_tuned"]
    rng = np.random.default_rng(0)
    results = {}
    outp = out_dir() / "temporal_results.json"
    if outp.exists():
        results = json.loads(outp.read_text())
    mapping = load_label_cfg()["worldcover"]["mapping"]
    for cell in cells:
        stable = None
        if a.wc2020:
            stable = map_worldcover(wc_raw(cell, "2020"), mapping) == map_worldcover(wc_raw(cell, "2021"), mapping)
            results.setdefault(cell.cell_id, {})["wc_stable_share"] = float(stable.mean())
        for y in [int(v) for v in a.years.split(",")]:
            eds = ["2021"] + (["2020"] if a.wc2020 and y == 2020 else [])
            for ed in eds:
                log.info("%s %d WorldCover %s", cell.cell_id, y, ed)
                r = run_cell_year(cell, y, ed, cc, th, rng, stable if ed == "2021" else None)
                results.setdefault(cell.cell_id, {})[f"{y}_wc{ed}"] = r
                if r:
                    log.info("  dates %d  model mIoU %.3f  baseline mIoU %.3f  ECE %.3f", r["n_dates"],
                             r["model"]["miou"] or -1, r["baseline_tuned"]["miou"] or -1,
                             r["calibration"].get("ece", float("nan")))
                outp.write_text(json.dumps(results, indent=1, default=float))
    print(outp)


if __name__ == "__main__":
    main()
