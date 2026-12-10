"""Segmentation losses on class-id targets with ignore id 0 (config/classes.yaml ignore_index).

Targets hold land-state class ids (0 = ignore, e.g. cloud / unlabeled). Logits have K channels for the
trained classes `class_ids` (in order). Pixels whose id is 0 or not trained contribute nothing.

Terms (config `loss.terms`, weighted sum):
  ce       cross-entropy with optional class weights + label smoothing
  focal    focal loss (Lin et al. 2017, arXiv:1708.02002), gamma configurable, class-weighted
  dice     multiclass soft Dice (Milletari et al. 2016, arXiv:1606.04797), mean over classes present
  tversky  Tversky loss (Salehi et al. 2017, arXiv:1706.05721) alpha/beta (recall-oriented if beta>alpha)
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn

IGN = -100


def id_to_index_lut(class_ids: list[int], ignore_index: int = 0, max_id: int = 255) -> torch.Tensor:
    lut = torch.full((max_id + 1,), IGN, dtype=torch.long)
    for k, cid in enumerate(class_ids):
        if cid == ignore_index:
            raise ValueError("ignore id cannot be a trained class")
        lut[cid] = k
    return lut


class SegLoss(nn.Module):
    def __init__(self, class_ids: list[int], terms: list[dict], ignore_index: int = 0,
                 class_weights: list[float] | None = None, focal_gamma: float = 2.0,
                 tversky: dict | None = None, label_smoothing: float = 0.0):
        super().__init__()
        self.register_buffer("lut", id_to_index_lut(class_ids, ignore_index))
        w = torch.tensor(class_weights, dtype=torch.float32) if class_weights is not None else None
        self.register_buffer("w", w if w is not None else torch.ones(len(class_ids)))
        self.use_w = class_weights is not None
        self.terms = [(t["name"], float(t.get("weight", 1.0))) for t in terms]
        for n, _ in self.terms:
            if n not in ("ce", "focal", "dice", "tversky"):
                raise ValueError(f"unknown loss term {n!r}")
        self.gamma = focal_gamma
        self.tv = tversky or {"alpha": 0.3, "beta": 0.7}
        self.ls = label_smoothing
        self.k = len(class_ids)

    def to_index(self, target_ids: torch.Tensor) -> torch.Tensor:
        return self.lut[target_ids.long().clamp(0, self.lut.numel() - 1)]

    def forward(self, logits: torch.Tensor, target_ids: torch.Tensor) -> tuple[torch.Tensor, dict]:
        logits = logits.float()
        t = self.to_index(target_ids)
        valid = t != IGN
        parts = {}
        if valid.sum() == 0:
            z = logits.sum() * 0.0
            return z, {n: 0.0 for n, _ in self.terms}
        total = 0.0
        for name, wt in self.terms:
            if name == "ce":
                v = F.cross_entropy(logits, t, weight=self.w if self.use_w else None, ignore_index=IGN,
                                    label_smoothing=self.ls)
            elif name == "focal":
                logp = F.log_softmax(logits, 1)
                tt = t.clamp(min=0)
                lp = logp.gather(1, tt[:, None])[:, 0]
                p = lp.exp()
                cw = self.w[tt] if self.use_w else torch.ones_like(p)
                v = (-(1 - p) ** self.gamma * lp * cw)[valid].sum() / cw[valid].sum()
            else:
                prob = logits.softmax(1)
                oh = F.one_hot(t.clamp(min=0), self.k).permute(0, 3, 1, 2).float()
                m = valid[:, None].float()
                prob, oh = prob * m, oh * m
                tp = (prob * oh).sum((0, 2, 3))
                fp = (prob * (1 - oh)).sum((0, 2, 3))
                fn = ((1 - prob) * oh).sum((0, 2, 3))
                present = oh.sum((0, 2, 3)) > 0
                eps = 1.0
                if name == "dice":
                    score = (2 * tp + eps) / (2 * tp + fp + fn + eps)
                else:
                    score = (tp + eps) / (tp + self.tv["alpha"] * fp + self.tv["beta"] * fn + eps)
                v = (1 - score)[present].mean()
            parts[name] = float(v.detach())
            total = total + wt * v
        return total, parts


def class_weights_from_freq(freq: dict[str, float], codes: list[str], power: float = 0.5) -> list[float]:
    """Inverse-frequency^power weights normalised to mean 1 over trained classes."""
    f = torch.tensor([max(freq.get(c, 0.0), 1e-6) for c in codes])
    w = (1.0 / f) ** power
    w = w / w.mean()
    return [float(x) for x in w]


def build_loss(cfg: dict, class_ids: list[int], class_freq: dict[str, float] | None = None) -> SegLoss:
    lc = cfg["loss"]
    codes = cfg["data"]["classes"]
    cw = lc.get("class_weights")
    if cw == "auto":
        cw = class_weights_from_freq(class_freq or {}, codes, lc.get("class_weight_power", 0.5)) if class_freq else None
    elif isinstance(cw, dict):
        cw = [float(cw.get(c, 1.0)) for c in codes]
    return SegLoss(class_ids, lc["terms"], 0, cw, lc.get("focal_gamma", 2.0), lc.get("tversky"),
                   lc.get("label_smoothing", 0.0))
