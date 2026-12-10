"""Generic training loop for any land-state segmentation model built by the factory.

    python -m llw.ml.train --config unetpp_effb2_s2 [--set train.epochs=5 --set data.chip_size=128] [--no-db]

Writes data/models/{name}/{version}/:
  config.yaml (resolved), norm_stats.json, best.pt, last.pt, history.csv/json, metrics.json (val/test,
  per class, confusion matrices, per cell, per season; baseline on the same pixels), splits.json,
  model_card.md, meta.json (model_version_id), model.onnx + onnx_meta.json (parity check).
Registers a `model_version` row (architecture, classes, config, metrics, artifact sha256).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import math
import os
import random
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

import numpy as np
import rasterio
import torch
from torch.utils.data import DataLoader

from llw.config import settings
from llw.grid import load_pilot_cells
from llw.ml import baseline as BL
from llw.ml import classes as C
from llw.ml.ard import SCL_INVALID, compute_indices
from llw.ml.cfg import dump_config, load_config
from llw.ml.dataset import (SegChipDataset, build_index, class_frequency, class_ids, compute_norm_stats,
                            dates_summary, label_files, make_sampler, prepare_input, save_index)
from llw.ml.infer import pick_device, predict_array
from llw.ml.losses import build_loss
from llw.ml.metrics import ConfusionMeter
from llw.ml.models import build_model, describe

log = logging.getLogger("llw.ml.train")
SEASONS = {"dry_jan_may": range(1, 6), "monsoon_jun_sep": range(6, 10), "post_oct_dec": range(10, 13)}


def seed_all(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def season_of(d: str) -> str:
    m = int(d[5:7])
    return next(k for k, v in SEASONS.items() if m in v)


def param_groups(model: torch.nn.Module, cfg: dict) -> list[dict]:
    o = cfg["optim"]
    mult = float(o.get("encoder_lr_mult", 1.0))
    enc = getattr(model, "encoder", None)
    if enc is None or mult == 1.0:
        return [{"params": [p for p in model.parameters() if p.requires_grad], "lr": o["lr"]}]
    eids = {id(p) for p in enc.parameters()}
    return [{"params": [p for p in model.parameters() if id(p) in eids], "lr": o["lr"] * mult},
            {"params": [p for p in model.parameters() if id(p) not in eids], "lr": o["lr"]}]


def make_optimizer(model, cfg):
    o = cfg["optim"]
    groups = param_groups(model, cfg)
    if o["name"] == "adamw":
        return torch.optim.AdamW(groups, lr=o["lr"], weight_decay=o.get("weight_decay", 0.0))
    if o["name"] == "adam":
        return torch.optim.Adam(groups, lr=o["lr"], weight_decay=o.get("weight_decay", 0.0))
    if o["name"] == "sgd":
        return torch.optim.SGD(groups, lr=o["lr"], momentum=o.get("momentum", 0.9), weight_decay=o.get("weight_decay", 0.0))
    raise ValueError(o["name"])


def make_scheduler(opt, cfg, total_steps: int, steps_per_epoch: int):
    s = cfg["sched"]
    warm = int(s.get("warmup_epochs", 0) * steps_per_epoch)
    minr = s.get("min_lr_ratio", 0.0)

    def f(step):
        if step < warm:
            return (step + 1) / max(warm, 1)
        if s["name"] == "cosine":
            p = (step - warm) / max(total_steps - warm, 1)
            return minr + (1 - minr) * 0.5 * (1 + math.cos(math.pi * min(p, 1.0)))
        if s["name"] == "step":
            return s.get("gamma", 0.1) ** ((step // steps_per_epoch) // s.get("step_epochs", 10))
        return 1.0
    return torch.optim.lr_scheduler.LambdaLR(opt, f)


@torch.no_grad()
def evaluate_chips(model, loader, device, ids, codes) -> dict:
    model.eval()
    cm = ConfusionMeter(ids, codes)
    lut = torch.tensor(ids, device=device)
    for x, y, _ in loader:
        p = lut[model(x.to(device)).argmax(1)]
        cm.update(p.cpu().numpy(), y.numpy())
    return cm.summary()


def evaluate_full(model, cfg, norm, cells: list[str], device, min_date_valid: float = 0.3,
                  baseline_th: dict | None = None) -> dict:
    """Full-raster sliding-window evaluation on every labelled date of `cells` (no chip selection),
    for the model AND the index baselines on exactly the same pixels."""
    ids, codes = class_ids(cfg), cfg["data"]["classes"]
    ic = cfg["infer"]
    lut = np.asarray(ids, np.uint8)
    model.eval()

    def fwd(xb):
        with torch.no_grad():
            return model(torch.from_numpy(xb).to(device)).float().softmax(1).cpu().numpy()

    meters = {"model": {}, "baseline_literature": {}, "baseline_tuned": {}}
    n_dates = {}
    for cell in cells:
        n_dates[cell] = 0
        for d, ard, lab in label_files(cell, cfg):
            with rasterio.open(ard) as s:
                raw = s.read()
            with rasterio.open(lab) as s:
                ref = s.read(1)
            x, valid = prepare_input(raw, cfg, norm)
            if valid.mean() < min_date_valid:
                continue
            n_dates[cell] += 1
            pred = lut[predict_array(fwd, x, len(ids), ic["window"], ic["overlap"], ic["batch_size"]).argmax(0)]
            refl = raw[:10].astype(np.float32) / 10000.0
            preds = {"model": pred,
                     "baseline_literature": BL.classify_refl(refl, valid, BL.DEFAULT_THRESHOLDS, ids)}
            if baseline_th:
                preds["baseline_tuned"] = BL.classify_refl(refl, valid, baseline_th, ids)
            refm = np.where(valid, ref, C.IGNORE)
            for k, p in preds.items():
                for key in (f"cell:{cell}", f"season:{season_of(d)}", "all"):
                    meters[k].setdefault(key, ConfusionMeter(ids, codes)).update(p, refm)
    out = {k: {kk: m.summary() for kk, m in v.items()} for k, v in meters.items() if v}
    out["n_dates"] = n_dates
    return out


def tune_baseline(cfg, cells: list[str], max_px_per_date: int = 5000, seed: int = 0) -> tuple[dict, float]:
    rng = np.random.default_rng(seed)
    M, N, B, R = [], [], [], []
    ids = class_ids(cfg)
    for cell in cells:
        for d, ard, lab in label_files(cell, cfg):
            with rasterio.open(ard) as s:
                raw = s.read()
            with rasterio.open(lab) as s:
                ref = s.read(1)
            valid = ~np.isin(raw[10], SCL_INVALID) & np.all(raw[:10] > 0, 0) & np.isin(ref, ids)
            rr, cc = np.nonzero(valid)
            if rr.size == 0:
                continue
            k = rng.choice(rr.size, min(max_px_per_date, rr.size), replace=False)
            refl = raw[:10, rr[k], cc[k]].astype(np.float32)[:, :, None] / 10000.0
            ind = compute_indices(refl, ["MNDWI", "NDVI", "BSI"])[:, :, 0]
            M.append(ind[0]); N.append(ind[1]); B.append(ind[2]); R.append(ref[rr[k], cc[k]])
    if not M:
        return dict(BL.DEFAULT_THRESHOLDS), float("nan")
    return BL.tune(np.concatenate(M), np.concatenate(N), np.concatenate(B), np.concatenate(R), ids)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def register_model_version(cfg, out_dir: Path, metrics: dict, ckpt: Path) -> str | None:
    try:
        from sqlalchemy import text

        from llw.db import tx
        T = C.load_taxonomy()
        classes = [{"id": T.id_of(c), "code": c} for c in cfg["data"]["classes"]]
        slim = {k: metrics.get(k) for k in ("val", "test", "best_epoch", "train_minutes")}
        with tx("ml") as c:
            mid = c.execute(text(
                "INSERT INTO model_version(name, task, architecture, classes, artifact_uri, artifact_sha256, "
                "training_data_snapshot, config, metrics) VALUES (:n,:t,:a,CAST(:cl AS jsonb),:u,:h,:s,"
                "CAST(:cf AS jsonb),CAST(:m AS jsonb)) RETURNING model_version_id"),
                {"n": cfg["name"], "t": cfg.get("task", "landstate_seg"), "a": describe(cfg),
                 "cl": json.dumps(classes), "u": str(out_dir), "h": sha256(ckpt),
                 "s": json.dumps(metrics.get("data_snapshot")), "cf": json.dumps(cfg, default=str),
                 "m": json.dumps(slim, default=str)}).scalar()
        return str(mid)
    except Exception as e:  # noqa: BLE001
        log.warning("model_version not registered (DB unavailable?): %s", e)
        return None


def fmt_table(summ: dict, codes: list[str]) -> str:
    rows = ["| metric | " + " | ".join(codes) + " | mIoU |", "|---|" + "---|" * (len(codes) + 1)]
    for m in ("iou", "precision", "recall", "f1"):
        vals = [summ["per_class"][c][m] for c in codes]
        rows.append(f"| {m} | " + " | ".join("-" if v is None else f"{v:.3f}" for v in vals) +
                    (f" | {summ['miou']:.3f} |" if m == "iou" and summ["miou"] is not None else " | |"))
    rows.append("| support px | " + " | ".join(str(summ["per_class"][c]["support_px"]) for c in codes) + " | |")
    return "\n".join(rows)


def write_model_card(out: Path, cfg: dict, metrics: dict) -> None:
    codes = cfg["data"]["classes"]
    sp = cfg["data"]["split"]
    L = [f"# Model card - {cfg['name']} ({out.name})", "",
         f"- Architecture: **{describe(cfg)}**; input channels: {', '.join(metrics['channels'])}",
         f"- Classes trained: {codes} (ids {class_ids(cfg)}); F (earth fill) NOT trained in v1 (no labels).",
         f"- Task: per-date land-state segmentation of Sentinel-2 L2A ARD (10 m), year {cfg['data']['year']}.",
         f"- Split (spatially blocked by cell): train {sp['train']}, val {sp['val']}, test {sp['test']}.",
         f"- Training data: {json.dumps(metrics['data_snapshot']['train'])}",
         f"- Best epoch {metrics['best_epoch']} (val chip mIoU {metrics['best_val_chip_miou']:.3f}); "
         f"wall clock {metrics['train_minutes']:.1f} min on {metrics['device']}.", "",
         "## Labels (weak)", "",
         "ESA WorldCover 2021 v200 mapped to land-state ids and cleaned with per-date spectral rules "
         "(`config/ml/labels.yaml`, `data/labels/label_report.md`). WV is a spectral *pseudo-label* "
         "(WorldCover has ~no herbaceous wetland here). Reference labels used for evaluation are equally weak: "
         "metrics measure agreement with cleaned WorldCover, not ground truth.", ""]
    for split in ("val", "test"):
        if split in metrics and "model" in metrics[split]:
            L += [f"## {split} ({', '.join(sp[split])}) - full-raster evaluation, all labelled 2021 dates", "",
                  "Model:", "", fmt_table(metrics[split]["model"]["all"], codes), ""]
            for b in ("baseline_tuned", "baseline_literature"):
                if b in metrics[split]:
                    L += [f"{b}:", "", fmt_table(metrics[split][b]["all"], codes), ""]
    L += ["## Limitations", "",
          "- Weak/noisy labels (WorldCover ~77% global OA), annual product vs per-date states; WV pseudo-labels unvalidated.",
          "- Trained on 2021 only; temporal generalisation to 2019-2026 not measured (radiometry harmonised by ARD).",
          "- 5 pilot cells only; test is a single urban cell; per-cell numbers carry large spatial variance.",
          "- No F (earth fill) class; change engine must derive F from transitions until hand labels exist.",
          "- Cloud/shadow masking relies on SCL; residual haze/cloud edges are not labelled and may be misclassified."]
    (out / "model_card.md").write_text("\n".join(L) + "\n")


def train(cfg: dict, register: bool = True) -> Path:
    t_start = time.time()
    seed_all(cfg["seed"])
    tc, dc = cfg["train"], cfg["data"]
    device = pick_device(tc.get("device", "auto"))
    ids, codes = class_ids(cfg), dc["classes"]
    version = cfg.get("version") or datetime.now().strftime("%Y%m%d-%H%M%S")
    out = settings().data_dir / "models" / cfg["name"] / version
    out.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(out / "train.log")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger("llw").addHandler(fh)
    log.info("device %s; output %s", device, out)
    run_id = None
    if register:
        try:
            from llw.db import start_run
            run_id = start_run("TRAIN", {"config": cfg, "out": str(out)})
        except Exception as e:  # noqa: BLE001
            log.warning("DB unavailable, pipeline_run not recorded: %s", e)

    refs = {s: build_index(cfg, s) for s in ("train", "val", "test")}
    if not refs["train"] or not refs["val"]:
        raise RuntimeError(f"no training/validation chips: {[(k, len(v)) for k, v in refs.items()]} - run llw.ml.labels first")
    splits_meta = {s: dates_summary(r) for s, r in refs.items()}
    (out / "splits.json").write_text(json.dumps({"split": dc["split"], "summary": splits_meta}, indent=2))
    for s, r in refs.items():
        save_index(r, out / f"chips_{s}.json")
    norm = compute_norm_stats(refs["train"], cfg, cfg["seed"])
    (out / "norm_stats.json").write_text(json.dumps(norm, indent=2))
    freq = class_frequency(refs["train"], codes)
    log.info("train class frequency (chip pixels): %s", freq)
    dump_config(cfg, out / "config.yaml")

    model = build_model(cfg).to(device)
    loss_fn = build_loss(cfg, ids, freq).to(device)
    log.info("model %s, %.2fM params; loss %s, class weights %s", describe(cfg),
             sum(p.numel() for p in model.parameters()) / 1e6, loss_fn.terms, loss_fn.w.tolist())
    bs, spe = tc["batch_size"], tc["steps_per_epoch"] or math.ceil(len(refs["train"]) / tc["batch_size"])
    ds_tr = SegChipDataset(refs["train"], cfg, norm, train=True, seed=cfg["seed"])
    ds_va = SegChipDataset(refs["val"], cfg, norm, train=False)
    dl_va = DataLoader(ds_va, batch_size=bs, shuffle=False, num_workers=0)
    opt = make_optimizer(model, cfg)
    sched = make_scheduler(opt, cfg, tc["epochs"] * spe, spe)
    amp = bool(tc.get("amp")) and device.type in ("mps", "cuda")
    best, best_ep, bad, hist = -1.0, -1, 0, []
    for ep in range(1, tc["epochs"] + 1):
        model.train()
        sampler = make_sampler(refs["train"], cfg, spe * bs, cfg["seed"] + ep)
        dl = DataLoader(ds_tr, batch_size=bs, sampler=sampler, num_workers=dc.get("num_workers", 0), drop_last=True)
        t0, tot, parts_acc, n = time.time(), 0.0, {}, 0
        for x, y, _ in dl:
            x, y = x.to(device), y.to(device)
            with torch.autocast(device.type, dtype=torch.bfloat16, enabled=amp):
                logits = model(x)
            loss, parts = loss_fn(logits, y)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            if tc.get("grad_clip"):
                torch.nn.utils.clip_grad_norm_(model.parameters(), tc["grad_clip"])
            opt.step()
            sched.step()
            tot += float(loss.detach())
            n += 1
            for k, v in parts.items():
                parts_acc[k] = parts_acc.get(k, 0.0) + v
        if device.type == "mps":
            torch.mps.synchronize()
        tr_time = time.time() - t0
        va = evaluate_chips(model, dl_va, device, ids, codes)
        row = {"epoch": ep, "train_loss": tot / max(n, 1), **{f"loss_{k}": v / max(n, 1) for k, v in parts_acc.items()},
               "val_miou": va["miou"], **{f"val_iou_{c}": va["per_class"][c]["iou"] for c in codes},
               "lr": opt.param_groups[-1]["lr"], "epoch_sec": tr_time, "elapsed_min": (time.time() - t_start) / 60}
        hist.append(row)
        log.info("ep %d loss %.4f val mIoU %.4f %s (%.0fs)", ep, row["train_loss"], va["miou"] or -1,
                 {c: round(va["per_class"][c]["iou"] or 0, 3) for c in codes}, tr_time)
        ck = {"model": model.state_dict(), "epoch": ep, "cfg": cfg, "norm": norm, "class_ids": ids}
        torch.save(ck, out / "last.pt")
        if (va["miou"] or 0) > best:
            best, best_ep, bad = va["miou"], ep, 0
            torch.save(ck, out / "best.pt")
        else:
            bad += 1
        with open(out / "history.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(hist[-1].keys()))
            w.writeheader()
            w.writerows(hist)
        if bad >= tc["early_stop_patience"]:
            log.info("early stopping at epoch %d", ep)
            break
        if (time.time() - t_start) / 60 > tc["max_minutes"]:
            log.info("wall-clock budget reached at epoch %d", ep)
            break
    train_min = (time.time() - t_start) / 60
    (out / "history.json").write_text(json.dumps(hist, indent=2))

    # ---- final evaluation with the best checkpoint
    model.load_state_dict(torch.load(out / "best.pt", map_location="cpu", weights_only=False)["model"])
    log.info("tuning index baseline on train cells")
    th, th_m = tune_baseline(cfg, dc["split"]["train"], seed=cfg["seed"])
    metrics = {"name": cfg["name"], "version": version, "architecture": describe(cfg), "device": str(device),
               "channels": norm["channels"], "classes": codes, "class_ids": ids, "best_epoch": best_ep,
               "best_val_chip_miou": best, "train_minutes": train_min, "epochs_run": len(hist),
               "train_class_frequency": freq, "baseline_thresholds_tuned": th, "baseline_tuned_train_miou": th_m,
               "baseline_thresholds_literature": BL.DEFAULT_THRESHOLDS,
               "data_snapshot": {s: {c: {"n_dates": v["n_dates"], "n_chips": v["n_chips"]} for c, v in m.items()}
                                 for s, m in splits_meta.items()}}
    for split in ("val", "test"):
        log.info("full-raster evaluation on %s", split)
        metrics[split] = evaluate_full(model, cfg, norm, dc["split"][split], device, baseline_th=th)
    log.info("full-raster evaluation on train cells (in-sample, for reference only)")
    metrics["train_in_sample"] = evaluate_full(model, cfg, norm, dc["split"]["train"], device, baseline_th=th)
    metrics["eval_minutes"] = (time.time() - t_start) / 60 - train_min
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    write_model_card(out, cfg, metrics)

    try:
        from llw.ml.infer import export_onnx
        metrics["onnx"] = export_onnx(out)
    except Exception as e:  # noqa: BLE001
        log.warning("ONNX export failed: %s", e)
        metrics["onnx"] = {"error": str(e)[:500]}
    mid = register_model_version(cfg, out, metrics, out / "best.pt") if register else None
    metrics["model_version_id"] = mid
    (out / "meta.json").write_text(json.dumps({"model_version_id": mid, "best_sha256": sha256(out / "best.pt")}, indent=2))
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    if run_id:
        from llw.db import finish_run
        finish_run(run_id, "OK", {"model_version_id": mid, "out": str(out), "best_epoch": best_ep,
                                  "val_miou": metrics["val"]["model"]["all"]["miou"],
                                  "test_miou": metrics["test"].get("model", {}).get("all", {}).get("miou"),
                                  "train_minutes": train_min})
    log.info("done: %s  val mIoU %.4f  test mIoU %.4f", out, metrics["val"]["model"]["all"]["miou"] or -1,
             metrics["test"].get("model", {}).get("all", {}).get("miou") or -1)
    logging.getLogger("llw").removeHandler(fh)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="unetpp_effb2_s2")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--no-db", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config, a.set)
    print(train(cfg, register=not a.no_db))


if __name__ == "__main__":
    main()
