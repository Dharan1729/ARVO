"""Multispectral first-layer adaptation of RGB-pretrained networks.

Pretrained encoders expect 3 channels. For N-band input we replace the first conv/patch-embedding
weight W[out, 3, k, k] with W'[out, N, k, k]:
  rgb_aware: W'[:, idx(B04)] = W[:, R], W'[:, idx(B03)] = W[:, G], W'[:, idx(B02)] = W[:, B];
             every other channel = mean_c W[:, c]; then W' *= 3 / N so the activation scale for
             z-scored inputs stays ~ that of the pretrained net. (cf. Prithvi/SatMAE practice of
             re-using RGB filters; smp's default instead cycles R,G,B over all channels.)
  smp:       W'[:, i] = W[:, i % 3] * 3 / N  (identical to smp.encoders._utils.patch_first_conv)
  random:    Kaiming init.
"""
from __future__ import annotations

import torch
from torch import nn


def find_first_conv(model: nn.Module, in_ch: int = 3) -> tuple[nn.Module, str, nn.Conv2d]:
    for name, mod in model.named_modules():
        if isinstance(mod, nn.Conv2d) and mod.in_channels == in_ch:
            parent_name, _, attr = name.rpartition(".")
            parent = model.get_submodule(parent_name) if parent_name else model
            return parent, attr, mod
    raise ValueError("no Conv2d with %d input channels found" % in_ch)


def expand_weight(w: torch.Tensor, n: int, mode: str, rgb_pos: tuple[int, int, int] | None) -> torch.Tensor:
    """w: [out, 3, kh, kw] in R,G,B order -> [out, n, kh, kw]."""
    out = torch.empty(w.shape[0], n, *w.shape[2:], dtype=w.dtype)
    if mode == "rgb_aware" and rgb_pos is not None:
        mean = w.mean(1)
        for i in range(n):
            out[:, i] = mean
        for c, pos in enumerate(rgb_pos):      # c: 0=R,1=G,2=B
            if pos is not None and 0 <= pos < n:
                out[:, pos] = w[:, c]
        return out * (3.0 / n)
    if mode in ("smp", "rgb_aware"):
        for i in range(n):
            out[:, i] = w[:, i % 3]
        return out * (3.0 / n)
    if mode == "random":
        nn.init.kaiming_normal_(out, mode="fan_out", nonlinearity="relu")
        return out
    raise ValueError(f"unknown first_conv_init {mode!r}")


def adapt_first_conv(model: nn.Module, n_in: int, mode: str = "rgb_aware",
                     rgb_pos: tuple[int, int, int] | None = None) -> nn.Module:
    """Replace the first 3-channel Conv2d of `model` by an n_in-channel conv with adapted weights."""
    if n_in == 3 and mode != "random":
        return model
    _, _, conv = find_first_conv(model, 3)
    # patch in place (keeps Conv2d subclasses such as static-same-padding convs intact)
    with torch.no_grad():
        conv.weight = nn.Parameter(expand_weight(conv.weight.detach().cpu(), n_in, mode, rgb_pos))
    conv.in_channels = n_in
    return model


def rgb_positions(bands: list[str]) -> tuple[int | None, int | None, int | None]:
    """Positions of (R,G,B) = (B04,B03,B02) in the input band list (None if absent)."""
    return tuple(bands.index(b) if b in bands else None for b in ("B04", "B03", "B02"))  # type: ignore[return-value]
