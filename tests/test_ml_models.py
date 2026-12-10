"""Model factory, multispectral adaptation and change-detection zoo."""
import os

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import pytest
import torch

from llw.ml.cfg import CFG_DIR, load_config
from llw.ml.models import build_model, in_channels
from llw.ml.models.adapt import adapt_first_conv, expand_weight, rgb_positions
from llw.ml.models.change import build_change_model, synthetic_pairs

torch.set_num_threads(1)
SEG_CONFIGS = sorted(p.stem for p in CFG_DIR.glob("*.yaml") if not p.stem.startswith("_") and p.stem != "labels")


@pytest.mark.parametrize("name", SEG_CONFIGS)
def test_factory_builds_every_config(name):
    cfg = load_config(name, ["model.encoder_weights=null"])      # offline: no weight download
    assert in_channels(cfg) >= 10 or cfg["model"]["family"] == "foundation"
    if cfg["model"]["family"] == "foundation":
        with pytest.raises(NotImplementedError, match="install|implement"):
            build_model(cfg)
        return
    if cfg["model"]["family"] == "hf_segformer":
        cfg["model"]["encoder_weights"] = None
    m = build_model(cfg).eval()
    x = torch.randn(1, in_channels(cfg), 64, 64)
    with torch.no_grad():
        y = m(x)
    assert y.shape == (1, len(cfg["data"]["classes"]), 64, 64)


def test_extra_channels_via_override():
    cfg = load_config("unetpp_effb2_s2", ["model.encoder_weights=null", "model.encoder=resnet18",
                                         "data.indices=[NDWI,MNDWI,NDVI,NDBI,BSI]"])
    assert in_channels(cfg) == 15
    y = build_model(cfg)(torch.randn(2, 15, 64, 64))
    assert y.shape == (2, 5, 64, 64)


def test_rgb_aware_first_conv():
    w = torch.randn(8, 3, 3, 3)
    bands = ["B02", "B03", "B04", "B08", "B11"]
    pos = rgb_positions(bands)
    assert pos == (2, 1, 0)
    e = expand_weight(w, 5, "rgb_aware", pos)
    s = 3 / 5
    assert torch.allclose(e[:, 2], w[:, 0] * s) and torch.allclose(e[:, 1], w[:, 1] * s)
    assert torch.allclose(e[:, 0], w[:, 2] * s) and torch.allclose(e[:, 3], w.mean(1) * s)
    conv = torch.nn.Sequential(torch.nn.Conv2d(3, 8, 3))
    adapt_first_conv(conv, 5, "rgb_aware", pos)
    assert conv[0].weight.shape == (8, 5, 3, 3) and conv[0].in_channels == 5


@pytest.mark.parametrize("name", ["fc_siam_diff", "fc_siam_conc", "tinycd", "bit"])
@pytest.mark.parametrize("cin", [10, 3])
def test_change_model_shapes(name, cin):
    m = build_change_model(name, cin).eval()
    with torch.no_grad():
        y = m(torch.randn(2, cin, 64, 64), torch.randn(2, cin, 64, 64))
    assert y.shape == (2, 2, 64, 64)


@pytest.mark.parametrize("name", ["fc_siam_diff", "fc_siam_conc", "tinycd", "bit"])
def test_change_model_overfits_synthetic_pairs(name):
    torch.manual_seed(0)
    x = torch.randn(4, 10, 32, 32)
    y = torch.ones(4, 32, 32, dtype=torch.long)
    for b in range(4):                                  # blocky single-date semantic labels
        y[b, (b * 6):(b * 6 + 12), 4:20] = 2 + b % 2
    x = x * 0.3 + y[:, None].float()                    # make classes spectrally visible
    x1, x2, ch = synthetic_pairs(x, y, p_same=0.25, generator=torch.Generator().manual_seed(0))
    m = build_change_model(name, 10)
    opt = torch.optim.Adam(m.parameters(), 2e-3)
    losses = []
    for _ in range(40):
        loss = torch.nn.functional.cross_entropy(m(x1, x2), ch, ignore_index=255)
        opt.zero_grad()
        loss.backward()
        opt.step()
        losses.append(loss.item())
    assert losses[-1] < 0.7 * losses[0], losses[::10]


def test_synthetic_pairs_labels():
    x = torch.randn(3, 4, 8, 8)
    y = torch.tensor([1, 3, 6]).view(3, 1, 1).expand(3, 8, 8).clone()
    y[0, 0, 0] = 0
    x1, x2, ch = synthetic_pairs(x, y, p_same=0.0, generator=torch.Generator().manual_seed(1))
    assert ch[0, 0, 0] == 255                       # ignore propagates
    assert (ch[:, 1:, 1:] == 1).all()               # all pairs differ -> change everywhere
    _, _, ch_same = synthetic_pairs(x, y, p_same=1.0)
    assert (ch_same[ch_same != 255] == 0).all()     # same chip -> no change
    a, b, c = synthetic_pairs(x, y, symmetric=True)
    assert a.shape[0] == 6 and torch.equal(a[3:], b[:3])
