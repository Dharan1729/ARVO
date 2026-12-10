"""BIT-style bitemporal image transformer (Chen, Qi, Shi, TGRS 2021, arXiv:2103.00208).

Pipeline (as in the paper):
  1. Siamese CNN backbone (ResNet-18, stages to stride 16, upsampled to stride 4, 1x1 -> C=32 channels).
  2. Semantic tokenizer: spatial attention maps A = softmax_HW(conv1x1(X)) for L tokens; T = A^T X  -> [B,L,C].
  3. Transformer encoder over the concatenated 2L tokens (+ learnable positional embedding) to model
     bitemporal context; split back into T1', T2'.
  4. Transformer decoder (Siamese): every pixel of X_i is a query attending to its tokens T_i'
     (cross-attention + MLP, no pixel self-attention) -> refined X_i'.
  5. Prediction head on |X1' - X2'|: conv3x3-BN-ReLU-conv3x3 -> logits, upsampled to input size.
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn


class _DecoderLayer(nn.Module):
    def __init__(self, c: int, heads: int, mlp: int, drop: float = 0.0):
        super().__init__()
        self.n1 = nn.LayerNorm(c)
        self.n_kv = nn.LayerNorm(c)
        self.attn = nn.MultiheadAttention(c, heads, dropout=drop, batch_first=True)
        self.n2 = nn.LayerNorm(c)
        self.mlp = nn.Sequential(nn.Linear(c, mlp), nn.GELU(), nn.Dropout(drop), nn.Linear(mlp, c))

    def forward(self, q, kv):
        kvn = self.n_kv(kv)
        q = q + self.attn(self.n1(q), kvn, kvn, need_weights=False)[0]
        return q + self.mlp(self.n2(q))


class BIT(nn.Module):
    def __init__(self, in_channels: int, n_classes: int = 2, backbone: str = "resnet18", pretrained: bool = False,
                 c: int = 32, n_tokens: int = 4, enc_depth: int = 1, dec_depth: int = 8, heads: int = 8,
                 mlp_ratio: int = 2):
        super().__init__()
        import timm
        self.backbone = timm.create_model(backbone, pretrained=pretrained, features_only=True,
                                          out_indices=(3,), in_chans=in_channels)   # stride 16
        cb = self.backbone.feature_info.channels()[-1]
        self.reduce = nn.Conv2d(cb, c, 3, padding=1)
        self.tok = nn.Conv2d(c, n_tokens, 1, bias=False)
        self.pos = nn.Parameter(torch.randn(1, 2 * n_tokens, c) * 0.02)
        el = nn.TransformerEncoderLayer(c, heads, c * mlp_ratio, dropout=0.0, batch_first=True, norm_first=True,
                                        activation="gelu")
        self.encoder = nn.TransformerEncoder(el, enc_depth)
        self.decoder = nn.ModuleList(_DecoderLayer(c, heads, c * mlp_ratio) for _ in range(dec_depth))
        self.head = nn.Sequential(nn.Conv2d(c, c, 3, padding=1), nn.BatchNorm2d(c), nn.ReLU(inplace=True),
                                  nn.Conv2d(c, n_classes, 3, padding=1))
        self.L = n_tokens

    def _features(self, x):
        f = self.backbone(x)[-1]
        f = F.interpolate(f, scale_factor=4, mode="bilinear", align_corners=False)   # stride 16 -> 4
        return self.reduce(f)

    def _tokens(self, x):
        a = self.tok(x).flatten(2).softmax(-1)              # [B,L,HW]
        return torch.einsum("blp,bcp->blc", a, x.flatten(2))  # [B,L,C]

    def _decode(self, x, tokens):
        B, C, H, W = x.shape
        q = x.flatten(2).transpose(1, 2)                    # [B,HW,C]
        for layer in self.decoder:
            q = layer(q, tokens)
        return q.transpose(1, 2).reshape(B, C, H, W)

    def forward(self, x1: torch.Tensor, x2: torch.Tensor) -> torch.Tensor:
        f1, f2 = self._features(x1), self._features(x2)
        t = torch.cat([self._tokens(f1), self._tokens(f2)], 1) + self.pos
        t = self.encoder(t)
        t1, t2 = t[:, : self.L], t[:, self.L:]
        d = torch.abs(self._decode(f1, t1) - self._decode(f2, t2))
        return F.interpolate(self.head(d), size=x1.shape[-2:], mode="bilinear", align_corners=False)
