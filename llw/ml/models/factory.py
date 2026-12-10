"""Model factory: build any land-state segmentation model from a config dict.

    model = build_model(cfg)            # cfg = llw.ml.cfg.load_config("unetpp_effb2_s2")
    logits = model(x)                   # x [B, C_in, H, W] -> [B, K, H, W], K = len(cfg.data.classes)

C_in = len(data.bands) + len(data.indices). Families:
  smp           segmentation-models-pytorch: any arch in smp.MODEL_ARCHITECTURES_MAPPING x any encoder
  hf_segformer  HuggingFace SegformerForSemanticSegmentation (nvidia/mit-b0..b5)
  foundation    GFM adapters (Prithvi/Clay/DOFA) - extension point
To register a brand-new family: add a builder function and an entry in FAMILIES.
"""
from __future__ import annotations

from typing import Callable

from torch import nn

from llw.ml.models.adapt import adapt_first_conv, rgb_positions


def in_channels(cfg: dict) -> int:
    return len(cfg["data"]["bands"]) + len(cfg["data"].get("indices") or [])


def num_outputs(cfg: dict) -> int:
    return len(cfg["data"]["classes"])


def _build_smp(cfg: dict) -> nn.Module:
    import segmentation_models_pytorch as smp
    m = cfg["model"]
    n_in, k = in_channels(cfg), num_outputs(cfg)
    weights = m.get("encoder_weights")
    init = m.get("first_conv_init", "rgb_aware")
    if weights and init == "rgb_aware":
        # build with 3 channels to keep the pretrained RGB filters, then adapt spectrally
        net = smp.create_model(m["arch"], encoder_name=m["encoder"], encoder_weights=weights,
                               in_channels=3, classes=k, **(m.get("kwargs") or {}))
        try:
            adapt_first_conv(net.encoder, n_in, "rgb_aware", rgb_positions(cfg["data"]["bands"]))
        except ValueError:      # encoder without a plain 3-ch Conv2d stem -> fall back to smp's own patching
            net = smp.create_model(m["arch"], encoder_name=m["encoder"], encoder_weights=weights,
                                   in_channels=n_in, classes=k, **(m.get("kwargs") or {}))
        return net
    net = smp.create_model(m["arch"], encoder_name=m["encoder"], encoder_weights=weights,
                           in_channels=n_in, classes=k, **(m.get("kwargs") or {}))
    if init == "random" and weights:
        adapt_first_conv(net.encoder, n_in, "random") if n_in == 3 else None
    return net


def _build_hf_segformer(cfg: dict) -> nn.Module:
    from llw.ml.models.hf_segformer import HFSegformer
    m = cfg["model"]
    return HFSegformer(m.get("hf_name", "nvidia/mit-b0"), in_channels(cfg), num_outputs(cfg),
                       pretrained=m.get("encoder_weights", "imagenet") is not None,
                       first_conv_init=m.get("first_conv_init", "rgb_aware"),
                       rgb_pos=rgb_positions(cfg["data"]["bands"]))


def _build_foundation(cfg: dict) -> nn.Module:
    from llw.ml.models.foundation import FoundationSegAdapter
    f = cfg["model"].get("foundation") or {}
    return FoundationSegAdapter(f.get("name", "?"), in_channels(cfg), num_outputs(cfg), cfg["data"]["bands"],
                                **(f.get("backbone_kwargs") or {}))


FAMILIES: dict[str, Callable[[dict], nn.Module]] = {
    "smp": _build_smp,
    "hf_segformer": _build_hf_segformer,
    "foundation": _build_foundation,
}


def build_model(cfg: dict) -> nn.Module:
    fam = cfg["model"].get("family", "smp")
    if fam not in FAMILIES:
        raise ValueError(f"unknown model.family {fam!r}; available: {sorted(FAMILIES)}")
    return FAMILIES[fam](cfg)


def describe(cfg: dict) -> str:
    m = cfg["model"]
    if m.get("family") == "hf_segformer":
        return f"HF-Segformer({m.get('hf_name')})"
    if m.get("family") == "foundation":
        return f"Foundation({(m.get('foundation') or {}).get('name')})"
    return f"{m['arch']}({m['encoder']},{m.get('encoder_weights')})"
