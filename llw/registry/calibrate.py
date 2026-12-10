"""Reproduce the statewide calibration of the polygon match score (read-only; writes nothing to the DB).

For every polygon source (L34, BaseLayers L14, SOI L32, Satellite-2022 L31) against all TGRAC L29
polygons, using the production scoring code (``reconcile.score_polygon_pairs``):

* best-IoU distribution per L29 polygon (with and without the L29 polygons that overlap nothing,
  to compare with docs/02 §2.4);
* the decision band (ACCEPT/PROPOSE/REJECT) shares for *mutual-best* pairs (each is the other's highest
  IoU — the likely correspondences) and for overlapping pairs that are best for neither side (slivers);
* for L34 (the only polygon source with names), the same for pairs whose names agree (≥ 0.85) or clearly
  disagree (< 0.4) — names as weak ground truth.

Run: ``python -m llw.registry.calibrate`` (≈ 1 min) → JSON on stdout.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from llw.db import tx
from llw.registry import common as C
from llw.registry import scoring as S
from llw.registry.reconcile import _load_polygons, _make_assets, score_polygon_pairs


def _bands(scores: pd.Series) -> dict:
    s = scores.to_numpy(dtype=float)
    if not len(s):
        return {"n": 0}
    return {"n": int(len(s)), "accept": round(float(np.mean(s >= S.ACCEPT)), 3),
            "propose": round(float(np.mean((s >= S.REJECT) & (s < S.ACCEPT))), 3),
            "reject": round(float(np.mean(s < S.REJECT)), 3)}


def _q(x: pd.Series) -> list[float]:
    return [round(float(v), 3) for v in x.quantile([0.1, 0.25, 0.5, 0.75, 0.9])]


def run() -> dict:
    from collections import Counter
    rep: Counter = Counter()
    out: dict = {"thresholds": {"accept": S.ACCEPT, "reject": S.REJECT},
                 "weights": {"iou": S.W_IOU, "containment": S.W_CONT, "name": S.W_NAME, "village": S.W_VILLAGE,
                             "iou_ref": S.IOU_REF}, "sources": {}}
    with tx() as c:
        l29 = _load_polygons(c, C.L29, None, rep)
        assets = _make_assets(l29, C.L29)
        for src in C.POLYGON_MATCH_SOURCES:
            recs = _load_polygons(c, src, None, rep)
            p = score_polygon_pairs(assets, recs, src)
            p["rka"] = p.groupby("ia").iou.rank(ascending=False, method="first")
            p["rkr"] = p.groupby("ir").iou.rank(ascending=False, method="first")
            best = p[p.rka == 1]
            best_all = pd.concat([best.iou, pd.Series(np.zeros(len(assets) - best.ia.nunique()))])
            mb, nb = p[(p.rka == 1) & (p.rkr == 1)], p[(p.rka > 1) & (p.rkr > 1)]
            r = {"pairs": int(len(p)),
                 "best_iou_quantiles_overlapping_only": _q(best.iou),
                 "best_iou_median_incl_no_overlap": round(float(best_all.median()), 3),
                 "share_l29_without_overlap": round(1 - best.ia.nunique() / len(assets), 3),
                 "mutual_best": _bands(mb.score), "non_best_overlaps": _bands(nb.score), "all_pairs": _bands(p.score),
                 "mutual_best_containment_quantiles": _q(mb.cont)}
            if src == C.L34:
                named = p[p.name_sim.notna()]
                agree, disagree = named[named.name_sim >= 0.85], named[named.name_sim < 0.4]
                r["names_agree"] = {**_bands(agree.score), "iou_quantiles": _q(agree.iou), "cont_quantiles": _q(agree.cont)}
                r["names_disagree"] = {**_bands(disagree.score), "iou_quantiles": _q(disagree.iou),
                                       "cont_quantiles": _q(disagree.cont)}
            out["sources"][src] = r
    out["geometry_repairs"] = {k: v for k, v in rep.items() if v}
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
