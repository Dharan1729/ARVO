"""Confusion-matrix based segmentation metrics in class-id space (ignore id excluded)."""
from __future__ import annotations

import numpy as np


class ConfusionMeter:
    """Accumulates a confusion matrix over trained class ids (rows = reference, cols = prediction)."""

    def __init__(self, class_ids: list[int], codes: list[str]):
        self.ids = list(class_ids)
        self.codes = list(codes)
        self.k = len(class_ids)
        self.lut = np.full(256, -1, np.int64)
        for i, c in enumerate(class_ids):
            self.lut[c] = i
        self.cm = np.zeros((self.k, self.k), np.int64)

    def update(self, pred_ids: np.ndarray, ref_ids: np.ndarray) -> None:
        r = self.lut[np.asarray(ref_ids, np.int64).ravel()]
        p = self.lut[np.asarray(pred_ids, np.int64).ravel()]
        ok = (r >= 0) & (p >= 0)
        self.cm += np.bincount(r[ok] * self.k + p[ok], minlength=self.k * self.k).reshape(self.k, self.k)

    def merge(self, other: "ConfusionMeter") -> None:
        self.cm += other.cm

    def summary(self) -> dict:
        return summarize(self.cm, self.codes)


def summarize(cm: np.ndarray, codes: list[str]) -> dict:
    cm = np.asarray(cm, np.float64)
    tp = np.diag(cm)
    ref = cm.sum(1)
    pred = cm.sum(0)
    with np.errstate(divide="ignore", invalid="ignore"):
        iou = tp / (ref + pred - tp)
        prec = tp / pred
        rec = tp / ref
        f1 = 2 * prec * rec / (prec + rec)
    per = {}
    for i, c in enumerate(codes):
        per[c] = {"iou": _f(iou[i]), "precision": _f(prec[i]), "recall": _f(rec[i]), "f1": _f(f1[i]),
                  "support_px": int(ref[i])}
    present = ref > 0
    miou = float(np.nanmean(np.where(present, iou, np.nan))) if present.any() else None
    total = cm.sum()
    return {"per_class": per, "miou": miou, "miou_classes": [c for c, p in zip(codes, present) if p],
            "overall_accuracy": float(tp.sum() / total) if total else None,
            "macro_f1": float(np.nanmean(np.where(present, f1, np.nan))) if present.any() else None,
            "n_pixels": int(total), "confusion_matrix": cm.astype(np.int64).tolist(), "codes": codes}


def _f(x) -> float | None:
    return None if not np.isfinite(x) else float(x)
