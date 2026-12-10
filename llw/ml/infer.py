"""Sliding-window inference of a trained land-state model over full-cell S2 ARD.

Outputs (CONTRACTS §3):
  data/products/{cell}/s2/{date}_landstate.tif  uint8 class id (argmax over trained classes; 0 = masked)
  data/products/{cell}/s2/{date}_prob.tif       uint8 prob*255, 6 bands, band i = class id i (untrained -> 0)
DB: cell_product rows (product 'landstate' and 'landstate_prob') when the matching cell_observation row
exists (written by imagery); otherwise the insert is skipped and counted.

Blending: windows of `infer.window` with `infer.overlap` overlap are weighted by a 2-D pyramid
(linear ramp) weight before accumulating softmax probabilities -> no seams.

Backends: PyTorch (mps/cpu/cuda) or ONNX Runtime CPU (`--backend onnx`, uses model.onnx in the model dir).

CLI:
  python -m llw.ml.infer --model data/models/unetpp_effb2_s2/<version> --cells all --start 2019-01-01 --end 2026-12-31
  python -m llw.ml.infer --model ... --export-onnx            # export + parity check only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
from datetime import date
from pathlib import Path

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np
import rasterio
import torch
import yaml

from llw.config import settings
from llw.grid import Cell, load_pilot_cells
from llw.ml import classes as C
from llw.ml.ard import list_s2_dates
from llw.ml.dataset import class_ids, prepare_input
from llw.ml.models import build_model

log = logging.getLogger("llw.ml.infer")


def pick_device(pref: str = "auto") -> torch.device:
    if pref != "auto":
        return torch.device(pref)
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


# ----------------------------------------------------------------------------- model loading
class LoadedModel:
    def __init__(self, model_dir: Path, device: str = "auto", backend: str = "torch"):
        self.dir = Path(model_dir)
        self.cfg = yaml.safe_load((self.dir / "config.yaml").read_text())
        self.norm = json.loads((self.dir / "norm_stats.json").read_text())
        self.ids = class_ids(self.cfg)
        meta = json.loads((self.dir / "meta.json").read_text()) if (self.dir / "meta.json").exists() else {}
        self.model_version_id = meta.get("model_version_id")
        self.backend = backend
        if backend == "torch":
            self.device = pick_device(device)
            cfg = json.loads(json.dumps(self.cfg))
            cfg["model"]["encoder_weights"] = None          # weights come from the checkpoint
            self.model = build_model(cfg)
            ck = torch.load(self.dir / "best.pt", map_location="cpu", weights_only=True)   # tensors + plain dicts only
            self.model.load_state_dict(ck["model"])
            self.model.to(self.device).eval()
        elif backend == "onnx":
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = int(os.environ.get("LLW_ORT_THREADS", "0")) or os.cpu_count() or 4
            self.sess = ort.InferenceSession(str(self.dir / "model.onnx"), so, providers=["CPUExecutionProvider"])
            self.onnx_window = json.loads((self.dir / "onnx_meta.json").read_text())["window"]
            self.device = torch.device("cpu")
        else:
            raise ValueError(backend)

    def forward(self, xb: np.ndarray) -> np.ndarray:
        """xb float32 [B,C,h,w] -> softmax probs float32 [B,K,h,w]."""
        if self.backend == "onnx":
            logits = self.sess.run(None, {"x": xb})[0]
            e = np.exp(logits - logits.max(1, keepdims=True))
            return e / e.sum(1, keepdims=True)
        with torch.no_grad():
            t = torch.from_numpy(xb).to(self.device)
            return self.model(t).float().softmax(1).cpu().numpy()


# ----------------------------------------------------------------------------- sliding window
def _ramp(n: int, overlap: int) -> np.ndarray:
    w = np.ones(n, np.float32)
    if overlap > 0:
        r = (np.arange(overlap, dtype=np.float32) + 1) / (overlap + 1)
        w[:overlap] = r
        w[-overlap:] = r[::-1]
    return w


def _starts(n: int, win: int, step: int) -> list[int]:
    if n <= win:
        return [0]
    s = list(range(0, n - win + 1, step))
    if s[-1] != n - win:
        s.append(n - win)
    return s


def predict_array(fwd, x: np.ndarray, k: int, window: int = 256, overlap: int = 64, batch: int = 8,
                  tta: bool = False) -> np.ndarray:
    """x float32 [C,H,W] (normalised) -> probs float32 [K,H,W] with pyramid-weighted blending."""
    Cn, H, W = x.shape
    ph, pw = max(0, window - H), max(0, window - W)
    if ph or pw:
        x = np.pad(x, ((0, 0), (0, ph), (0, pw)), mode="reflect")
    Hp, Wp = x.shape[1:]
    acc = np.zeros((k, Hp, Wp), np.float32)
    wsum = np.zeros((Hp, Wp), np.float32)
    wt = np.outer(_ramp(window, overlap), _ramp(window, overlap))
    pos = [(r, c) for r in _starts(Hp, window, window - overlap) for c in _starts(Wp, window, window - overlap)]
    for i in range(0, len(pos), batch):
        chunk = pos[i:i + batch]
        xb = np.stack([x[:, r:r + window, c:c + window] for r, c in chunk])
        p = fwd(xb)
        if tta:
            p = p + fwd(xb[..., ::-1].copy())[..., ::-1]
            p = p + fwd(xb[..., ::-1, :].copy())[..., ::-1, :]
            p = p / 3
        for (r, c), pi in zip(chunk, p):
            acc[:, r:r + window, c:c + window] += pi * wt
            wsum[r:r + window, c:c + window] += wt
    return (acc / np.maximum(wsum, 1e-6))[:, :H, :W]


def predict_file(lm: LoadedModel, ard: Path) -> tuple[np.ndarray, np.ndarray]:
    """-> (class-id map uint8 [H,W] with 0 where masked, probs float32 [K,H,W])."""
    with rasterio.open(ard) as s:
        raw = s.read()
    x, valid = prepare_input(raw, lm.cfg, lm.norm)
    ic = lm.cfg["infer"]
    win = lm.onnx_window if lm.backend == "onnx" else ic["window"]
    probs = predict_array(lm.forward, x, len(lm.ids), win, ic["overlap"], ic["batch_size"], ic.get("tta", False))
    ids = np.asarray(lm.ids, np.uint8)
    cls = ids[probs.argmax(0)]
    cls[~valid] = C.IGNORE
    return cls, probs


def write_products(cell: Cell, d: str, cls: np.ndarray, probs: np.ndarray, ids: list[int], tags: dict,
                   out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    T = C.load_taxonomy()
    prof = dict(driver="GTiff", width=cell.width, height=cell.height, crs=cell.crs, transform=cell.transform,
                tiled=True, blockxsize=256, blockysize=256, compress="deflate", dtype="uint8")
    p1 = out_dir / f"{d}_landstate.tif"
    with rasterio.open(p1, "w", count=1, nodata=0, photometric="palette", **prof) as dst:
        dst.write(cls, 1)
        dst.set_band_description(1, "landstate_class_id")
        dst.update_tags(**{k: str(v) for k, v in tags.items()},
                        classes=json.dumps({c.id: c.code for c in T.classes}))
        dst.write_colormap(1, {c.id: tuple(int(c.color[i:i + 2], 16) for i in (1, 3, 5)) + (255,) for c in T.classes})
    nb = max(c.id for c in T.classes)
    pb = np.zeros((nb, cell.height, cell.width), np.uint8)
    valid = cls != C.IGNORE
    for k, cid in enumerate(ids):
        pb[cid - 1] = np.where(valid, np.round(probs[k] * 255), 0).astype(np.uint8)
    p2 = out_dir / f"{d}_prob.tif"
    with rasterio.open(p2, "w", count=nb, nodata=None, **prof) as dst:
        dst.write(pb)
        for c in T.classes:
            dst.set_band_description(c.id, f"p_{c.code}" + ("" if c.id in ids else "_untrained"))
        dst.update_tags(**{k: str(v) for k, v in tags.items()}, scale="1/255")
    return p1, p2


# ----------------------------------------------------------------------------- ONNX
def export_onnx(model_dir: Path, window: int | None = None, opset: int = 17, atol: float = 1e-3) -> dict:
    """Export best.pt to model.onnx (fixed HxW = window, dynamic batch) and check parity vs PyTorch CPU."""
    model_dir = Path(model_dir)
    lm = LoadedModel(model_dir, device="cpu")
    window = window or lm.cfg["infer"]["window"]
    cin = len(lm.norm["channels"])
    m = lm.model.cpu().eval()
    x = torch.randn(2, cin, window, window, generator=torch.Generator().manual_seed(0))
    out = model_dir / "model.onnx"
    torch.onnx.export(m, (x,), str(out), input_names=["x"], output_names=["logits"], opset_version=opset,
                      dynamic_axes={"x": {0: "b"}, "logits": {0: "b"}}, dynamo=False)
    rep = onnx_parity(m, out, x, atol)
    rep.update({"window": window, "opset": opset, "in_channels": cin,
                "sha256": hashlib.sha256(out.read_bytes()).hexdigest()})
    (model_dir / "onnx_meta.json").write_text(json.dumps(rep, indent=2))
    return rep


def onnx_parity(model: torch.nn.Module, onnx_path: Path, x: torch.Tensor, atol: float = 1e-3) -> dict:
    import onnxruntime as ort
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    with torch.no_grad():
        ref = model(x).numpy()
    got = sess.run(None, {"x": x.numpy()})[0]
    diff = np.abs(ref - got)
    pr = torch.from_numpy(ref).softmax(1).numpy()
    pg = torch.from_numpy(got).softmax(1).numpy()
    return {"max_abs_logit_diff": float(diff.max()), "mean_abs_logit_diff": float(diff.mean()),
            "max_abs_prob_diff": float(np.abs(pr - pg).max()),
            "argmax_agreement": float((ref.argmax(1) == got.argmax(1)).mean()),
            "parity_ok": bool(np.abs(pr - pg).max() < atol)}


# ----------------------------------------------------------------------------- DB
def register_products(rows: list[dict], model_version_id: str | None, run_id: str | None) -> dict:
    """Insert cell_product rows where cell_observation exists. Returns counts."""
    stats = {"inserted": 0, "skipped_no_observation": 0, "db_error": None}
    try:
        from sqlalchemy import text

        from llw.db import tx
        with tx("ml") as c:
            for r in rows:
                ok = c.execute(text("SELECT 1 FROM cell_observation WHERE cell_id=:c AND obs_date=:d AND collection=:k"),
                               r).scalar()
                if not ok:
                    stats["skipped_no_observation"] += 1
                    continue
                c.execute(text(
                    "INSERT INTO cell_product(cell_id, obs_date, collection, product, uri, model_version_id, run_id) "
                    "VALUES (:c,:d,:k,:p,:u,:m,:r) ON CONFLICT (cell_id, obs_date, collection, product) "
                    "DO UPDATE SET uri=EXCLUDED.uri, model_version_id=EXCLUDED.model_version_id, run_id=EXCLUDED.run_id"),
                    {**r, "m": model_version_id, "r": run_id})
                stats["inserted"] += 1
    except Exception as e:  # noqa: BLE001
        stats["db_error"] = str(e)[:300]
        log.warning("cell_product registration skipped: %s", e)
    return stats


def s2_collection_name() -> str:
    """cell_observation.collection value used by the imagery component for S2 ARD (matches data/ard/{cell}/s2)."""
    return "s2"


def run_inference(model_dir: Path, cells: list[Cell], start: date | None, end: date | None, backend: str = "torch",
                  device: str = "auto", overwrite: bool = False, register: bool = True, out_root: Path | None = None,
                  limit: int | None = None) -> dict:
    lm = LoadedModel(model_dir, device, backend)
    name, version = lm.cfg.get("name"), Path(model_dir).name
    out_root = out_root or settings().data_dir / "products"
    run_id = None
    if register:
        try:
            from llw.db import start_run
            run_id = start_run("INFER", {"model_dir": str(model_dir), "cells": [c.cell_id for c in cells],
                                         "start": str(start), "end": str(end), "backend": backend},
                               lm.model_version_id)
        except Exception as e:  # noqa: BLE001
            log.warning("DB unavailable (%s); products written without DB rows", e)
            register = False
    tags = {"model_name": name, "model_version": version, "model_version_id": lm.model_version_id, "backend": backend}
    rows, times, n_done, n_skip = [], [], 0, 0
    coll = s2_collection_name()
    for cell in cells:
        dates = list_s2_dates(cell.cell_id, start, end)
        for dt, ard in dates[: limit or None]:
            d = dt.isoformat()
            od = out_root / cell.cell_id / "s2"
            if not overwrite and (od / f"{d}_landstate.tif").exists() and (od / f"{d}_prob.tif").exists():
                n_skip += 1
            else:
                t0 = time.perf_counter()
                cls, probs = predict_file(lm, ard)
                if lm.device.type == "mps":
                    torch.mps.synchronize()
                times.append(time.perf_counter() - t0)
                write_products(cell, d, cls, probs, lm.ids, {**tags, "ard": ard.name}, od)
                n_done += 1
            rows.append({"c": cell.cell_id, "d": dt, "k": coll, "p": "landstate", "u": str(od / f"{d}_landstate.tif")})
            rows.append({"c": cell.cell_id, "d": dt, "k": coll, "p": "landstate_prob", "u": str(od / f"{d}_prob.tif")})
        log.info("%s: %d dates processed", cell.cell_id, len(dates))
    stats = {"n_predicted": n_done, "n_skipped_existing": n_skip, "backend": backend, "device": str(lm.device),
             "sec_per_cell_date_mean": float(np.mean(times)) if times else None,
             "sec_per_cell_date_median": float(np.median(times)) if times else None}
    if register:
        stats["db"] = register_products(rows, lm.model_version_id, run_id)
        from llw.db import finish_run
        finish_run(run_id, "OK", stats)
    log.info("inference stats: %s", stats)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, help="model dir data/models/{name}/{version}")
    ap.add_argument("--cells", default="all")
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat)
    ap.add_argument("--backend", choices=["torch", "onnx"], default="torch")
    ap.add_argument("--device", default="auto")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--no-db", action="store_true")
    ap.add_argument("--limit", type=int, help="max dates per cell (timing runs)")
    ap.add_argument("--out", type=Path, help="override products root (e.g. for timing runs)")
    ap.add_argument("--export-onnx", action="store_true", help="export model.onnx + parity check, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.export_onnx:
        print(json.dumps(export_onnx(a.model), indent=2))
        return
    cells = [c for c in load_pilot_cells() if a.cells == "all" or c.cell_id in a.cells.split(",")]
    print(json.dumps(run_inference(a.model, cells, a.start, a.end, a.backend, a.device, a.overwrite, not a.no_db,
                                   a.out, a.limit), indent=2, default=str))


if __name__ == "__main__":
    main()
