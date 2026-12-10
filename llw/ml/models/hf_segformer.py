"""HuggingFace SegFormer (Xie et al. 2021, arXiv:2105.15203) behind the common seg-model interface.

forward(x[B,N,H,W]) -> logits[B,K,H,W]; SegFormer natively predicts at H/4, we bilinearly upsample.
Multispectral input: the first overlapping patch-embedding conv (3->C1) is adapted to N channels
(llw.ml.models.adapt). Pretrained encoder weights from `nvidia/mit-b{0..5}` (ImageNet-1k);
decode head is randomly initialised for our K classes.
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn

from llw.ml.models.adapt import adapt_first_conv


class HFSegformer(nn.Module):
    def __init__(self, hf_name: str, in_channels: int, num_classes: int, pretrained: bool = True,
                 first_conv_init: str = "rgb_aware", rgb_pos=None):
        super().__init__()
        from transformers import SegformerConfig, SegformerForSemanticSegmentation
        from transformers.utils import logging as hf_logging
        hf_logging.set_verbosity_error()
        if pretrained:
            self.net = SegformerForSemanticSegmentation.from_pretrained(
                hf_name, num_labels=num_classes, ignore_mismatched_sizes=True)
        else:
            cfg = SegformerConfig.from_pretrained(hf_name, num_labels=num_classes)
            self.net = SegformerForSemanticSegmentation(cfg)
        self.net.config.num_channels = in_channels
        adapt_first_conv(self.net.segformer, in_channels,   # first 3-ch conv = stage-0 patch embedding
                         first_conv_init if pretrained else "random", rgb_pos)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        logits = self.net(pixel_values=x).logits
        return F.interpolate(logits, size=x.shape[-2:], mode="bilinear", align_corners=False)
