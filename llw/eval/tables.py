"""Render the eval JSON outputs (data/eval/*) into markdown tables + small CSVs for docs/eval/.

    python -m llw.eval.tables          # -> data/eval/tables.md, docs/eval/*.csv
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from llw.config import REPO_ROOT, settings

CODES = ["W", "WV", "V", "S", "I"]
ROLE = {"C01": "test (urban)", "C02": "train (peri-urban)", "C03": "train (peri-urban)", "C04": "val (rural)",
        "C05": "train (rural)"}
DOCS = REPO_ROOT / "docs" / "eval"


def f3(x):
    return "-" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.3f}"


def md(df: pd.DataFrame) -> str:
    return df.to_markdown(index=False) + "\n"


def loco(E: Path) -> str:
    p = E / "loco_loco_unetpp_effb2_s2_e10.json"
    if not p.exists():
        return "_LOCO not finished_\n"
    r = json.loads(p.read_text())
    rows = pd.DataFrame(r["rows"])
    rows.to_csv(DOCS / "loco_folds.csv", index=False)
    L = []
    for meth in ("model", "baseline_tuned", "baseline_literature"):
        d = rows[rows["method"] == meth][["fold", "stratum", "val", "best_epoch", "miou"] + [f"iou_{c}" for c in CODES]]
        L.append(f"**{meth}**\n\n" + md(d.round(3)))
        if meth in r:
            o = r[meth]["overall"]
            L.append("mean ± std (5 folds): mIoU " + f"{o['miou']['mean']:.3f} ± {o['miou']['std']:.3f}; " +
                     ", ".join(f"{c} {o['iou_' + c]['mean']:.3f} ± {o['iou_' + c]['std']:.3f}" for c in CODES) +
                     "; by stratum: " + ", ".join(f"{k} {v['mean']:.3f} (n={v['n']})"
                                                  for k, v in r[meth]["by_stratum"].items()) + "\n")
    return "\n".join(L)


def temporal(E: Path) -> str:
    p = E / "temporal" / "temporal_results.json"
    r = json.loads(p.read_text())
    rows = []
    for cell, yrs in r.items():
        for k, v in yrs.items():
            if not isinstance(v, dict) or "model" not in v:
                continue
            y, src = k.split("_")
            row = {"cell": cell, "role": ROLE[cell], "year": int(y), "labels": src, "dates": v["n_dates"],
                   "model_miou": v["model"]["miou"], "baseline_miou": v["baseline_tuned"]["miou"],
                   **{f"model_{c}": v["model"]["per_class"][c]["iou"] for c in CODES},
                   "model_oa": v["model"]["overall_accuracy"]}
            if "model_wc_stable" in v:
                row["model_miou_stable"] = v["model_wc_stable"]["miou"]
                row["baseline_miou_stable"] = v["baseline_tuned_wc_stable"]["miou"]
            row["ece"] = v["calibration"].get("ece")
            rows.append(row)
    df = pd.DataFrame(rows).sort_values(["cell", "year", "labels"])
    df.to_csv(DOCS / "temporal_holdout.csv", index=False)
    d21 = df[df["labels"] == "wc2021"]
    piv = d21.pivot(index="cell", columns="year", values="model_miou")
    base = d21.pivot(index="cell", columns="year", values="baseline_miou")
    L = ["model mIoU by cell × year (WorldCover-2021-based labels):\n", md(piv.round(3).reset_index()),
         "tuned index baseline mIoU, same pixels:\n", md(base.round(3).reset_index())]
    delta = piv.sub(piv[2021], axis=0)
    dbase = base.sub(base[2021], axis=0)
    L += ["Δ model mIoU vs 2021:\n", md(delta.round(3).reset_index()),
          "Δ baseline mIoU vs 2021:\n", md(dbase.round(3).reset_index())]
    if "model_miou_stable" in d21:
        st = d21.pivot(index="cell", columns="year", values="model_miou_stable")
        L += ["model mIoU on WC2020==WC2021 stable pixels:\n", md(st.round(3).reset_index())]
    pc = d21.groupby("year")[[f"model_{c}" for c in CODES] + ["model_miou", "baseline_miou"]].mean()
    L += ["mean over 5 cells, per class:\n", md(pc.round(3).reset_index())]
    w20 = df[df["year"] == 2020].pivot(index="cell", columns="labels", values=["model_miou", "baseline_miou"])
    L += ["2020 dates: labels from WC2021 vs WC2020:\n", md(w20.round(3).reset_index())]
    return "\n".join(L)


def calibration(E: Path) -> str:
    p = E / "calibration_results.json"
    if not p.exists():
        return "_calibration not run_\n"
    r = json.loads(p.read_text())
    b = pd.DataFrame(r["test_C01_2021_bins"])
    b.to_csv(DOCS / "reliability_C01_2021.csv", index=False)
    L = ["reliability C01 2021:\n", md(b.round(3)),
         "above threshold:\n", md(pd.DataFrame(r["test_C01_2021_above_threshold"]).T.round(3).reset_index()),
         f"T fit on C04 2021 = {r['temperature_fit_on_val_C04_2021']:.3f}\n",
         "raw vs temp-scaled (subsample):\n",
         md(pd.DataFrame({k: r[k] for k in ("test_C01_2021_samples_raw", "test_C01_2021_samples_temp_scaled",
                                             "val_C04_2021_samples_raw", "val_C04_2021_samples_temp_scaled")}).T
            .round(4).reset_index())]
    cw = []
    for c, v in r["test_C01_2021_classwise"].items():
        for bb in v["bins"]:
            cw.append({"pred_class": c, **bb})
    L += ["classwise C01 2021:\n", md(pd.DataFrame(cw).round(3))]
    pcy = pd.DataFrame(r["per_cell_year"]).T[["ece", "mce", "mean_conf", "agreement", "n_px"]]
    L += ["ECE per cell-year:\n", md(pcy.astype(float).round(3).reset_index())]
    return "\n".join(L)


def change(E: Path) -> str:
    r = json.loads((E / "change_proxies.json").read_text())
    rows = []
    for k, e in r["engines"].items():
        rows.append({"engine": k, "alerts": e["alerted"], "revert_rate": e["revert_rate"],
                     "revert_rate_12m_followup": e["revert_rate_alerts_with_12m_followup"],
                     "per_100_assets_month": e["per_100_assets_month"],
                     "non_reverted_per_100_assets_month": e["non_reverted_per_100_assets_month"],
                     "latency_median_d": e["latency_days"]["median"], "latency_p25": e["latency_days"]["p25"],
                     "latency_p75": e["latency_days"]["p75"],
                     "first_seen_first_3m": e["first_seen_in_first_3_monitoring_months_share"],
                     "alert_to_revert_median_d": e["alert_to_revert_days"]["median"]})
    df = pd.DataFrame(rows)
    df.to_csv(DOCS / "change_proxies_engines.csv", index=False)
    L = [md(df.round(3))]
    for k, e in r["engines"].items():
        L.append(f"### {k}\n")
        L.append("by stratum:\n\n" + md(pd.DataFrame(e["by_stratum"]).T.round(3).reset_index()))
        L.append("by type:\n\n" + md(pd.DataFrame(e["by_type"]).T.round(3).reset_index()))
        L.append("by zone:\n\n" + md(pd.DataFrame(e["by_zone"]).T.round(3).reset_index()))
        L.append("by alert calendar month:\n\n" + md(pd.DataFrame(e["by_alert_calendar_month"]).T.round(3).reset_index()))
        L.append("latency by type: " + json.dumps(e["latency_days_by_type"]) + "\n")
    for p in r["pairs"]:
        L.append(f"### pair {p['a']} vs {p['b']}\n\n" + json.dumps(p["total"], indent=1) +
                 f"\n\ntype agreement {p['type_agreement_of_overlapping_a']}\n\n" + json.dumps(p["type_pairs"]) + "\n")
    return "\n".join(L)


def main():
    E = settings().data_dir / "eval"
    DOCS.mkdir(parents=True, exist_ok=True)
    parts = [("LOCO", loco), ("Temporal", temporal), ("Calibration", calibration), ("Change proxies", change)]
    out = []
    for name, fn in parts:
        try:
            out.append(f"## {name}\n\n" + fn(E))
        except Exception as e:  # noqa: BLE001
            out.append(f"## {name}\n\n_error: {e}_\n")
    (E / "tables.md").write_text("\n".join(out))
    print(E / "tables.md")


if __name__ == "__main__":
    main()
