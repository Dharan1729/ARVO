"""ChangeStar-style single-temporal supervision (Zheng et al., ICCV 2021, arXiv:2108.07002).

Idea: bitemporal change labels are expensive, but single-date semantic labels are cheap. Pair two
*different* single-date chips (random permutation within a batch) to obtain a pseudo bitemporal pair
whose change label is derived from their semantic labels. The paper's ChangeMixin also enforces temporal
symmetry, which we provide by returning both orders on request.

`synthetic_pairs` supports:
  mode="semantic":  change = class(t1) != class(t2)  (from-to aware; both labelled)
  mode="object":    change = (class(t1) in target) XOR (class(t2) in target)  (paper's building case)
  p_same: fraction of pairs that re-use the same chip (with independent radiometric jitter) as negatives,
          so the model also learns "no change despite radiometric difference".
Ignored where either date's label is the ignore id (change label = ignore_change, default 255).

Limitation (stated in the paper and true here): synthetic pairs are spatially unrelated scenes, so the
model never sees real seasonal nuisance change or misregistration; it is a bootstrap, not a substitute
for real bitemporal labels (none exist for this project yet).
"""
from __future__ import annotations

import torch


def synthetic_pairs(x: torch.Tensor, y: torch.Tensor, mode: str = "semantic", target_ids: list[int] | None = None,
                    p_same: float = 0.25, ignore_id: int = 0, ignore_change: int = 255, jitter: float = 0.05,
                    symmetric: bool = False, generator: torch.Generator | None = None):
    """x [B,C,H,W] single-date chips, y [B,H,W] class ids -> (x1, x2, change[B,H,W] long)."""
    B = x.shape[0]
    g = generator
    perm = torch.randperm(B, generator=g)
    if B > 1:   # derangement-ish: avoid accidental identity pairs (they're added explicitly via p_same)
        same_pos = perm == torch.arange(B)
        perm[same_pos] = (perm[same_pos] + 1) % B
    use_same = torch.rand(B, generator=g) < p_same
    idx2 = torch.where(use_same, torch.arange(B), perm)
    x1, y1 = x, y
    x2, y2 = x[idx2].clone(), y[idx2]
    if jitter > 0:
        gain = 1 + jitter * (2 * torch.rand(B, x.shape[1], 1, 1, generator=g) - 1)
        off = jitter * (2 * torch.rand(B, x.shape[1], 1, 1, generator=g) - 1)
        x2 = x2 * gain.to(x) + off.to(x)
    if mode == "semantic":
        ch = (y1 != y2).long()
    elif mode == "object":
        tid = torch.tensor(target_ids or [], device=y.device)
        ch = (torch.isin(y1, tid) ^ torch.isin(y2, tid)).long()
    else:
        raise ValueError(mode)
    ch[(y1 == ignore_id) | (y2 == ignore_id)] = ignore_change
    if symmetric:
        return torch.cat([x1, x2]), torch.cat([x2, x1]), torch.cat([ch, ch])
    return x1, x2, ch
