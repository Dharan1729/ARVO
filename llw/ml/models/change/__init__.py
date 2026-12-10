"""Bitemporal change-detection zoo (Tier B / future experiments).

NOTE: no real bitemporal change labels exist for this project yet. These models are implemented and
unit-tested (shapes + ability to overfit a synthetic batch); they can be bootstrapped with ChangeStar-style
synthetic pairs from single-date labels (`changestar.synthetic_pairs`) but are NOT trained/validated on
real Telangana change.

    m = build_change_model("bit", in_channels=10)      # m(x1, x2) -> logits [B, 2, H, W]
"""
from __future__ import annotations

from torch import nn

from llw.ml.models.change.bit import BIT
from llw.ml.models.change.changestar import synthetic_pairs
from llw.ml.models.change.fc_siam import FCSiam, fc_siam_conc, fc_siam_diff
from llw.ml.models.change.tinycd import TinyCD

CHANGE_MODELS = {
    "fc_siam_diff": fc_siam_diff,
    "fc_siam_conc": fc_siam_conc,
    "tinycd": TinyCD,
    "bit": BIT,
}


def build_change_model(name: str, in_channels: int, n_classes: int = 2, **kwargs) -> nn.Module:
    if name not in CHANGE_MODELS:
        raise ValueError(f"unknown change model {name!r}; available {sorted(CHANGE_MODELS)}")
    return CHANGE_MODELS[name](in_channels, n_classes, **kwargs)


__all__ = ["BIT", "CHANGE_MODELS", "FCSiam", "TinyCD", "build_change_model", "fc_siam_conc", "fc_siam_diff",
           "synthetic_pairs"]
