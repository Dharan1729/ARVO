"""Losses ignore class id 0; metrics; config overrides."""
import numpy as np
import pytest
import torch

from llw.ml import classes as C
from llw.ml.cfg import apply_overrides, load_config
from llw.ml.losses import SegLoss, build_loss
from llw.ml.metrics import ConfusionMeter

IDS = [C.W, C.WV, C.V, C.S, C.I]


@pytest.mark.parametrize("term", ["ce", "focal", "dice", "tversky"])
def test_loss_ignores_index_0(term):
    torch.manual_seed(0)
    loss = SegLoss(IDS, [{"name": term, "weight": 1.0}], 0, [1.0, 2.0, 1.0, 1.5, 1.0])
    y = torch.tensor(IDS)[torch.randint(0, 5, (2, 16, 16))]
    y[:, :8] = 0                                       # top half ignored
    y[0, 0, 0] = C.F                                   # untrained id -> also ignored
    logits = torch.randn(2, 5, 16, 16, requires_grad=True)
    l1, _ = loss(logits, y)
    l1.backward()
    assert torch.all(logits.grad[:, :, :8] == 0) and torch.all(logits.grad[0, :, 0, 0] == 0)
    logits2 = logits.detach().clone()
    logits2[:, :, :8] = torch.randn(2, 5, 8, 16) * 10  # changing ignored pixels doesn't change loss
    l2, _ = loss(logits2, y)
    assert torch.allclose(l1.detach(), l2, atol=1e-5)


def test_loss_all_ignored_is_zero():
    loss = SegLoss(IDS, [{"name": "ce"}, {"name": "dice"}])
    v, _ = loss(torch.randn(1, 5, 4, 4, requires_grad=True), torch.zeros(1, 4, 4, dtype=torch.long))
    assert v.item() == 0.0


def test_build_loss_auto_weights():
    cfg = load_config("unetpp_effb2_s2")
    lf = build_loss(cfg, IDS, {"W": 0.01, "WV": 0.001, "V": 0.7, "S": 0.09, "I": 0.2})
    w = lf.w.tolist()
    assert w[1] > w[0] > w[4] > w[2] and abs(np.mean(w) - 1) < 1e-5


def test_confusion_metrics():
    cm = ConfusionMeter(IDS, ["W", "WV", "V", "S", "I"])
    ref = np.array([C.W, C.W, C.V, C.V, 0, C.I])
    pred = np.array([C.W, C.V, C.V, C.V, C.W, C.I])
    cm.update(pred, ref)
    s = cm.summary()
    assert s["n_pixels"] == 5                          # ignore excluded
    assert s["per_class"]["W"]["iou"] == pytest.approx(0.5)
    assert s["per_class"]["V"]["iou"] == pytest.approx(2 / 3)
    assert s["per_class"]["WV"]["iou"] is None and "WV" not in s["miou_classes"]


def test_config_overrides_and_inheritance():
    cfg = load_config("unetpp_r34_s2", ["train.epochs=3", "data.indices=[MNDWI]", "model.kwargs.x=null"])
    assert cfg["model"]["arch"] == "UnetPlusPlus" and cfg["model"]["encoder"] == "resnet34"
    assert cfg["train"]["epochs"] == 3 and cfg["data"]["indices"] == ["MNDWI"]
    with pytest.raises(ValueError):
        apply_overrides(cfg, ["novalue"])
