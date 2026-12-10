"""Dataset split leakage, chip index, normalisation, and an end-to-end tiny train -> infer -> ONNX run
on synthetic ARD (no network, no real data)."""
import json
import os

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np
import pytest
import torch

import llw.config as lc
from llw.ml import classes as C
from llw.ml.cfg import load_config
from llw.ml.dataset import SegChipDataset, build_index, check_split, compute_norm_stats
from llw.ml.synthetic import fake_cell, make_synthetic_cell

torch.set_num_threads(1)


@pytest.fixture()
def synth(tmp_path, monkeypatch):
    monkeypatch.setenv("LLW_DATA_DIR", str(tmp_path))
    lc.settings.cache_clear()
    cells = {cid: fake_cell(cid, 160) for cid in ("T01", "T02", "T03")}
    for i, c in enumerate(cells.values()):
        make_synthetic_cell(tmp_path, c, n_dates=2, seed=i)
    cfg = load_config("unetpp_effb2_s2", [
        "model.encoder=resnet18", "model.encoder_weights=null", "model.kwargs={}", "data.chip_size=64",
        "data.train_stride=48", "data.eval_stride=64", "data.split={train: [T01], val: [T02], test: [T03]}",
        "train.epochs=2", "train.steps_per_epoch=3", "train.batch_size=4", "train.device=cpu",
        "infer.window=64", "infer.overlap=16", "infer.batch_size=4", "data.norm.max_pixels_per_date=2000",
        "version=test"])
    yield tmp_path, cells, cfg
    lc.settings.cache_clear()


def test_split_has_no_cell_leakage():
    cfg = load_config("unetpp_effb2_s2")
    sp = check_split(cfg)
    allc = sp["train"] + sp["val"] + sp["test"]
    assert len(allc) == len(set(allc))
    bad = load_config("unetpp_effb2_s2", ["data.split={train: [C01, C02], val: [C02], test: [C03]}"])
    with pytest.raises(ValueError, match="leakage"):
        check_split(bad)


def test_index_and_dataset(synth):
    _, _, cfg = synth
    refs = {s: build_index(cfg, s) for s in ("train", "val", "test")}
    for s, r in refs.items():
        assert r and {x.cell_id for x in r} == set(cfg["data"]["split"][s])
        assert all(x.valid_frac >= cfg["data"]["min_valid_frac"] for x in r)
    norm = compute_norm_stats(refs["train"], cfg)
    assert len(norm["mean"]) == 15
    ds = SegChipDataset(refs["train"], cfg, norm, train=True)
    x, y, _ = ds[0]
    assert x.shape == (15, 64, 64) and y.shape == (64, 64) and x.dtype == torch.float32
    assert set(np.unique(y.numpy())) <= {0, C.W, C.WV, C.V, C.S, C.I}
    assert torch.isfinite(x).all()


def test_end_to_end_train_infer_onnx(synth):
    tmp, cells, cfg = synth
    from llw.ml.infer import LoadedModel, predict_file, write_products
    from llw.ml.train import train
    out = train(cfg, register=False)
    for f in ("config.yaml", "norm_stats.json", "best.pt", "metrics.json", "model_card.md", "history.csv",
              "model.onnx", "onnx_meta.json"):
        assert (out / f).exists(), f
    m = json.loads((out / "metrics.json").read_text())
    assert "model" in m["test"] and "baseline_tuned" in m["test"]
    assert m["onnx"]["parity_ok"], m["onnx"]
    lm = LoadedModel(out, device="cpu")
    ard = sorted((tmp / "ard" / "T03" / "s2").glob("*.tif"))[0]
    cls, probs = predict_file(lm, ard)
    assert cls.shape == (160, 160) and probs.shape == (5, 160, 160)
    assert np.allclose(probs.sum(0), 1, atol=1e-4)
    p1, p2 = write_products(cells["T03"], "2021-01-05", cls, probs, lm.ids, {}, tmp / "products" / "T03" / "s2")
    import rasterio
    with rasterio.open(p2) as s:
        assert s.count == 6 and s.read(C.F).max() == 0          # untrained F band = 0
    lo = LoadedModel(out, backend="onnx")
    cls_o, probs_o = predict_file(lo, ard)
    assert np.abs(probs_o - probs).max() < 1e-3 and (cls_o == cls).mean() > 0.999
