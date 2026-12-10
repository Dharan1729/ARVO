"""Leave-one-cell-out (LOCO) cross-validation of the land-state segmentation model.

Each fold holds out one pilot cell as TEST, uses one other cell as VAL (model selection / early stop),
and trains on the remaining three. The C01 fold uses exactly the v1 split (train C02,C03,C05 / val C04),
so it doubles as "v1 retrained with the shortened recipe" for a fair comparison with the full v1 run.

Training reuses llw.ml.train.train() unchanged. Two post-training steps that LOCO does not need are
skipped in THIS process only (monkeypatched, llw/ml is not edited): the in-sample evaluation on the train
cells and the ONNX export. No model_version row is registered (register=False).

  python -m llw.eval.loco run --fold C01 [--epochs 10] [--config unetpp_effb2_s2]
  python -m llw.eval.loco summarize [--name loco_unetpp_effb2_s2] [--tag e10]

Metrics are agreement with cleaned WorldCover-2021 weak labels (NOT ground truth).
"""
from __future__ import annotations

import argparse
import json
import logging
import os

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np

from llw.config import settings

CELLS = ["C01", "C02", "C03", "C04", "C05"]
STRATUM = {"C01": "urban", "C02": "periurban", "C03": "periurban", "C04": "rural", "C05": "rural"}
# test -> val. Chosen so that every training set keeps at least one cell of each non-test stratum where possible.
VAL_OF = {"C01": "C04", "C02": "C05", "C03": "C04", "C04": "C02", "C05": "C03"}
CODES = ["W", "WV", "V", "S", "I"]


def fold_split(test: str) -> dict:
    val = VAL_OF[test]
    return {"train": [c for c in CELLS if c not in (test, val)], "val": [val], "test": [test]}


def run_fold(test: str, config: str, epochs: int, name: str, tag: str) -> None:
    import llw.ml.infer as infer_mod
    import llw.ml.train as T
    from llw.ml.cfg import load_config

    sp = fold_split(test)
    cfg = load_config(config, [f"train.epochs={epochs}", "train.max_minutes=60"])
    cfg["data"]["split"] = sp
    cfg["name"] = name
    cfg["version"] = f"fold_{test}_{tag}"

    orig_eval = T.evaluate_full

    def eval_skip_train(model, cfg_, norm, cells, device, **kw):
        if list(cells) == list(sp["train"]):
            return {"skipped": "in-sample eval skipped in LOCO"}
        return orig_eval(model, cfg_, norm, cells, device, **kw)

    T.evaluate_full = eval_skip_train
    infer_mod.export_onnx = lambda *_a, **_k: {"skipped": "onnx export skipped in LOCO"}
    T.train(cfg, register=False)


def _row(summ: dict) -> dict:
    r = {f"iou_{c}": summ["per_class"][c]["iou"] for c in CODES}
    r["miou"] = summ["miou"]
    r["oa"] = summ.get("oa") or summ.get("overall_accuracy")
    return r


def summarize(name: str, tag: str) -> dict:
    root = settings().data_dir / "models" / name
    rows = []
    for test in CELLS:
        p = root / f"fold_{test}_{tag}" / "metrics.json"
        if not p.exists():
            continue
        m = json.loads(p.read_text())
        base = {"fold": test, "stratum": STRATUM[test], "val": VAL_OF[test],
                "best_epoch": m["best_epoch"], "train_minutes": round(m["train_minutes"], 1)}
        for meth in ("model", "baseline_tuned", "baseline_literature"):
            if meth in m["test"]:
                rows.append({**base, "method": meth, **_row(m["test"][meth]["all"])})
    out = {"rows": rows}
    for meth in ("model", "baseline_tuned", "baseline_literature"):
        rr = [r for r in rows if r["method"] == meth]
        if not rr:
            continue
        agg = {}
        for k in ["miou"] + [f"iou_{c}" for c in CODES]:
            v = np.array([r[k] for r in rr if r[k] is not None], float)
            agg[k] = {"mean": float(v.mean()), "std": float(v.std(ddof=1)) if v.size > 1 else 0.0, "n": int(v.size)}
        by_stratum = {}
        for s in ("urban", "periurban", "rural"):
            v = np.array([r["miou"] for r in rr if r["stratum"] == s], float)
            if v.size:
                by_stratum[s] = {"mean": float(v.mean()), "n": int(v.size)}
        out[meth] = {"overall": agg, "by_stratum": by_stratum}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--fold", required=True, choices=CELLS)
    r.add_argument("--config", default="unetpp_effb2_s2")
    r.add_argument("--epochs", type=int, default=10)
    r.add_argument("--name", default="loco_unetpp_effb2_s2")
    r.add_argument("--tag", default="e10")
    s = sub.add_parser("summarize")
    s.add_argument("--name", default="loco_unetpp_effb2_s2")
    s.add_argument("--tag", default="e10")
    s.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd == "run":
        run_fold(a.fold, a.config, a.epochs, a.name, a.tag)
    else:
        res = summarize(a.name, a.tag)
        out = a.out or str(settings().data_dir / "eval" / f"loco_{a.name}_{a.tag}.json")
        with open(out, "w") as f:
            json.dump(res, f, indent=2)
        print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
