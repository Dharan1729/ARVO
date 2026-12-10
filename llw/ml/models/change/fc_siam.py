"""FC-Siam-conc and FC-Siam-diff (Daudt, Le Saux, Boulch, ICIP 2018, arXiv:1810.08462).

Fully-convolutional U-Net-like encoder shared (Siamese) between the two dates; 4 levels with
16/32/64/128 filters (2,2,3,3 conv-BN-ReLU-Dropout per level, 2x2 max-pool). The decoder mirrors the
encoder with transposed convolutions; skip connections are
  conc: concat(skip_t1, skip_t2)        diff: |skip_t1 - skip_t2|
The bottleneck input to the decoder is the date-2 deepest feature (as in the reference implementation).
Output: logits [B, n_classes(=2: no-change/change), H, W]. Works for any in_channels (S2 10 bands, RGB...).
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn


def _cbr(i, o, p):
    return [nn.Conv2d(i, o, 3, padding=1), nn.BatchNorm2d(o), nn.ReLU(inplace=True), nn.Dropout2d(p)]


class _Encoder(nn.Module):
    def __init__(self, in_ch: int, ch=(16, 32, 64, 128), p: float = 0.2):
        super().__init__()
        n_convs = (2, 2, 3, 3)
        self.levels = nn.ModuleList()
        prev = in_ch
        for c, n in zip(ch, n_convs):
            layers = []
            for j in range(n):
                layers += _cbr(prev if j == 0 else c, c, p)
            self.levels.append(nn.Sequential(*layers))
            prev = c

    def forward(self, x):
        skips = []
        for lvl in self.levels:
            x = lvl(x)
            skips.append(x)
            x = F.max_pool2d(x, 2)
        return x, skips


class FCSiam(nn.Module):
    def __init__(self, in_channels: int, n_classes: int = 2, mode: str = "diff", ch=(16, 32, 64, 128), dropout=0.2):
        super().__init__()
        assert mode in ("diff", "conc")
        self.mode = mode
        self.enc = _Encoder(in_channels, ch, dropout)
        mult = 2 if mode == "conc" else 1
        n_convs = (2, 2, 3, 3)
        self.up = nn.ModuleList()
        self.dec = nn.ModuleList()
        prev = ch[-1]
        for lvl in reversed(range(4)):
            c = ch[lvl]
            self.up.append(nn.ConvTranspose2d(prev, c, 3, stride=2, padding=1, output_padding=1))
            n = n_convs[lvl]
            out_last = ch[lvl - 1] if lvl > 0 else ch[0]
            layers = []
            for j in range(n):
                i = c + mult * c if j == 0 else c
                o = c if j < n - 1 else out_last
                layers += _cbr(i, o, dropout)
            self.dec.append(nn.Sequential(*layers))
            prev = out_last
        self.head = nn.Conv2d(ch[0], n_classes, 3, padding=1)

    def forward(self, x1: torch.Tensor, x2: torch.Tensor) -> torch.Tensor:
        _, s1 = self.enc(x1)
        b2, s2 = self.enc(x2)
        x = b2
        for i, lvl in enumerate(reversed(range(4))):
            x = self.up[i](x)
            a, b = s1[lvl], s2[lvl]
            x = x[..., : a.shape[-2], : a.shape[-1]]
            skip = torch.abs(a - b) if self.mode == "diff" else torch.cat([a, b], 1)
            x = self.dec[i](torch.cat([x, skip], 1))
        return self.head(x)


def fc_siam_diff(in_channels: int, n_classes: int = 2, **kw) -> FCSiam:
    return FCSiam(in_channels, n_classes, "diff", **kw)


def fc_siam_conc(in_channels: int, n_classes: int = 2, **kw) -> FCSiam:
    return FCSiam(in_channels, n_classes, "conc", **kw)
