"""Extension point for geospatial foundation models (GFMs) behind the common seg interface.

Supported names (adapters are skeletons until the optional dependency is installed):
  prithvi_eo_v2_300 / prithvi_eo_v2_600   Prithvi-EO-2.0 (arXiv:2412.02732) via TerraTorch
  clay_v1                                 Clay Foundation Model v1 (github.com/Clay-foundation/model)
  dofa_base                               DOFA (arXiv:2403.15356), wavelength-conditioned dynamic patch embed

How to enable (example Prithvi):
  1. .venv/bin/pip install terratorch          (pulls torchgeo, lightning; ~1-2 GB with weights)
  2. Set `model.family: foundation`, `model.foundation.name: prithvi_eo_v2_300` and the bands Prithvi was
     pretrained on (HLS: B02,B03,B04,B8A,B11,B12) in data.bands (see config/ml/prithvi_eo2_s2.yaml).
  3. Implement `_build_prithvi` below: terratorch.registry.BACKBONE_REGISTRY.build("prithvi_eo_v2_300",
     pretrained=True, bands=[...]) -> ViT features; add a UPerNet/UNet decoder (terratorch EncoderDecoderFactory
     does this) and return logits at input resolution [B,K,H,W].
  4. Normalisation: Prithvi ships its own HLS mean/std; prefer those over our per-band z-score.
  5. Run `pytest tests/test_ml_models.py` — the factory test will exercise the new adapter.
"""
from __future__ import annotations

import importlib.util

from torch import nn

_REQUIRES = {
    "prithvi_eo_v2_300": "terratorch", "prithvi_eo_v2_600": "terratorch",
    "clay_v1": "claymodel", "dofa_base": "torchgeo",
}


class FoundationSegAdapter(nn.Module):
    """Skeleton adapter. Raises NotImplementedError with instructions unless implemented & installed."""

    def __init__(self, name: str, in_channels: int, num_classes: int, bands: list[str], **kwargs):
        super().__init__()
        pkg = _REQUIRES.get(name)
        if pkg is None:
            raise NotImplementedError(f"unknown foundation model {name!r}; known: {sorted(_REQUIRES)}")
        if importlib.util.find_spec(pkg) is None:
            raise NotImplementedError(
                f"Foundation model {name!r} needs the optional package {pkg!r} which is not installed. "
                f"Install it (`.venv/bin/pip install {pkg}`) and implement the adapter in "
                f"llw/ml/models/foundation.py (see module docstring for the step-by-step).")
        raise NotImplementedError(
            f"{pkg!r} is installed but the {name!r} adapter is not implemented yet; "
            f"follow the steps in llw/ml/models/foundation.py docstring.")

    def forward(self, x):  # pragma: no cover
        raise NotImplementedError
