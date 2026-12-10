"""TinyCD-style lightweight change detector (Codegoni, Lombardi, Ferrari 2022, arXiv:2207.13159).

Faithful to the paper's three ideas, compactly:
  1. Siamese low-level backbone: only the first (low-level) stages of EfficientNet-B4 (timm, features_only,
     stem + first 4 block-stages, MAMB-mixed at strides 4/8/16 (32/56/112 ch), ~1.4M params here; the paper keeps the first 4 blocks of an
     ImageNet EfficientNet-B4, ~0.3M params total). Deeper blocks are dropped. `in_chans` adapted by timm.
  2. Mix and Attention Mask Block (MAMB): features of t1/t2 are channel-*interleaved* ([a1,b1,a2,b2,...])
     and mixed by a grouped conv (groups=C, i.e. each pair of same-channel features is mixed by its own
     2-input filter) -> PReLU -> grouped conv -> one feature map per level ("Mix"). From the mixed map a
     1-channel spatial attention mask (sigmoid) is produced and used to weight the upsampling path.
  3. Up-sampling decoder with skip masks, and a pixel-wise MLP (1x1 convs) classifier.
Output: logits [B, n_classes, H, W] (n_classes=2; the paper uses 1 sigmoid output - equivalent).
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn


def interleave(a: torch.Tensor, b: torch.Tensor) -> torch.Tensor:
    """[B,C,H,W] x2 -> [B,2C,H,W] ordered a0,b0,a1,b1,..."""
    B, C, H, W = a.shape
    return torch.stack([a, b], 2).reshape(B, 2 * C, H, W)


class Mix(nn.Module):
    """Grouped temporal mixing of interleaved bitemporal features (MAMB 'mix' part)."""

    def __init__(self, c: int):
        super().__init__()
        self.mix = nn.Sequential(nn.Conv2d(2 * c, c, 3, padding=1, groups=c), nn.PReLU(c),
                                 nn.InstanceNorm2d(c, affine=True),
                                 nn.Conv2d(c, c, 3, padding=1, groups=c), nn.PReLU(c))

    def forward(self, a, b):
        return self.mix(interleave(a, b))


class UpMask(nn.Module):
    """Upsample the decoder state, fuse with the mixed skip, produce an attention mask that gates it."""

    def __init__(self, c_in: int, c_skip: int, c_out: int):
        super().__init__()
        self.fuse = nn.Sequential(nn.Conv2d(c_in + c_skip, c_out, 3, padding=1), nn.BatchNorm2d(c_out), nn.PReLU(c_out))
        self.mask = nn.Sequential(nn.Conv2d(c_out, 1, 1), nn.Sigmoid())

    def forward(self, x, skip):
        x = F.interpolate(x, size=skip.shape[-2:], mode="bilinear", align_corners=False)
        y = self.fuse(torch.cat([x, skip], 1))
        return y * self.mask(y)


class _EffNetLowLevel(nn.Module):
    """Stem + first `n_blocks` block-stages of a timm EfficientNet; returns the output of each stage
    from `first_out` on. Later stages are discarded (not just unused) to keep the model tiny."""

    def __init__(self, name: str, in_chans: int, pretrained: bool, n_blocks: int = 3, first_out: int = 0):
        super().__init__()
        import timm
        full = timm.create_model(name, pretrained=pretrained, in_chans=in_chans)
        self.stem = nn.Sequential(full.conv_stem, full.bn1)
        self.blocks = nn.ModuleList(full.blocks[:n_blocks])
        self.first_out = first_out
        with torch.no_grad():
            outs = self.forward(torch.zeros(1, in_chans, 64, 64))
        self.channels = [o.shape[1] for o in outs]

    def forward(self, x):
        x = self.stem(x)
        outs = []
        for i, b in enumerate(self.blocks):
            x = b(x)
            if i >= self.first_out:
                outs.append(x)
        return outs


class TinyCD(nn.Module):
    def __init__(self, in_channels: int, n_classes: int = 2, backbone: str = "efficientnet_b4",
                 pretrained: bool = False, n_stages: int = 3, dec_ch: int = 32):
        super().__init__()
        self.backbone = _EffNetLowLevel(backbone, in_channels, pretrained, n_blocks=n_stages + 1, first_out=1)
        chs = self.backbone.channels
        self.mix = nn.ModuleList(Mix(c) for c in chs)
        self.ups = nn.ModuleList()
        prev = chs[-1]
        for c in reversed(chs[:-1]):
            self.ups.append(UpMask(prev, c, dec_ch))
            prev = dec_ch
        self.classifier = nn.Sequential(nn.Conv2d(prev, dec_ch, 1), nn.PReLU(dec_ch),
                                        nn.Conv2d(dec_ch, 16, 1), nn.PReLU(16), nn.Conv2d(16, n_classes, 1))

    def forward(self, x1: torch.Tensor, x2: torch.Tensor) -> torch.Tensor:
        f1, f2 = self.backbone(x1), self.backbone(x2)
        m = [mx(a, b) for mx, a, b in zip(self.mix, f1, f2)]
        x = m[-1]
        for up, skip in zip(self.ups, reversed(m[:-1])):
            x = up(x, skip)
        return F.interpolate(self.classifier(x), size=x1.shape[-2:], mode="bilinear", align_corners=False)
