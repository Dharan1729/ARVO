"""Chip dataset for per-date land-state segmentation on S2 ARD + per-date weak labels.

Index:  for each cell in a split, each per-date label file data/labels/{cell}/{suffix}/{date}_label.tif
        (written by llw.ml.labels) and its ARD data/ard/{cell}/s2/{date}.tif, chips of `chip_size` on a
        regular grid (stride `train_stride` for train, `eval_stride` for val/test; last row/col aligned
        to the edge) are kept if valid fraction >= min_valid_frac and labelled fraction >= min_labeled_frac.
Split:  spatially blocked BY CELL (config data.split) - a cell is in exactly one split (asserted).
Norm:   per-channel z-score (bands + indices) from a random pixel sample of the TRAIN split only;
        saved as norm_stats.json next to the model and re-used at inference.
Masked: cloud/shadow/nodata pixels have label 0 (ignored) and input set to 0 (= channel mean after z-score).
Sampling: chip weight = sum_c frac_c * (1/freq_c)^power (clipped) -> oversamples chips with rare classes
        (W, WV, I, S) - see make_sampler.
Augment (train only): random flips / rot90; radiometric jitter on reflectance BEFORE index computation
        (global gain, per-band gain, offset, gaussian noise) so indices stay physically consistent.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import numpy as np
import rasterio
import torch
from rasterio.windows import Window
from torch.utils.data import Dataset, WeightedRandomSampler

from llw.config import settings
from llw.ml import classes as C
from llw.ml.ard import S2_BANDS, SCL_INVALID, build_input, s2_dir

log = logging.getLogger("llw.ml.dataset")


@dataclass
class ChipRef:
    cell_id: str
    date: str
    ard: str
    label: str
    row: int
    col: int
    size: int
    valid_frac: float
    hist: list[int]          # pixel counts per trained class (order of cfg.data.classes)


def channel_names(cfg: dict) -> list[str]:
    return list(cfg["data"]["bands"]) + list(cfg["data"].get("indices") or [])


def class_ids(cfg: dict) -> list[int]:
    return C.load_taxonomy().ids(cfg["data"]["classes"])


def check_split(cfg: dict) -> dict[str, list[str]]:
    sp = cfg["data"]["split"]
    seen: dict[str, str] = {}
    for name, cells in sp.items():
        for c in cells:
            if c in seen:
                raise ValueError(f"cell {c} in both {seen[c]} and {name} splits (spatial leakage)")
            seen[c] = name
    return sp


def _grid(n: int, size: int, stride: int) -> list[int]:
    if n <= size:
        return [0]
    pos = list(range(0, n - size + 1, stride))
    if pos[-1] != n - size:
        pos.append(n - size)
    return pos


def label_files(cell_id: str, cfg: dict) -> list[tuple[str, Path, Path]]:
    ld = settings().data_dir / "labels" / cell_id / cfg["data"]["label_dir_suffix"]
    out = []
    if not ld.exists():
        return out
    for p in sorted(ld.glob("*_label.tif")):
        d = p.name.split("_")[0]
        ard = s2_dir(cell_id) / f"{d}.tif"
        if ard.exists():
            out.append((d, ard, p))
    return out


def build_index(cfg: dict, split: str) -> list[ChipRef]:
    dc = cfg["data"]
    size = dc["chip_size"]
    stride = dc["train_stride"] if split == "train" else dc["eval_stride"]
    ids = class_ids(cfg)
    lut = np.full(256, -1, np.int64)
    for k, cid in enumerate(ids):
        lut[cid] = k
    refs: list[ChipRef] = []
    for cell in check_split(cfg)[split]:
        for d, ard, lab in label_files(cell, cfg):
            with rasterio.open(lab) as s:
                vf_date = float(s.tags().get("valid_fraction", 1.0))
                if vf_date < dc.get("min_date_valid_frac", 0.0):
                    continue
                L = s.read(1)
            with rasterio.open(ard) as s:
                scl = s.read(11)
                b1 = s.read(1)
            valid = ~np.isin(scl, SCL_INVALID) & (b1 > 0)
            H, W = L.shape
            for r in _grid(H, size, stride):
                for c in _grid(W, size, stride):
                    v = valid[r:r + size, c:c + size]
                    vf = float(v.mean())
                    if vf < dc["min_valid_frac"]:
                        continue
                    l = lut[L[r:r + size, c:c + size]]
                    hist = np.bincount(l[l >= 0], minlength=len(ids))
                    if hist.sum() / l.size < dc["min_labeled_frac"]:
                        continue
                    refs.append(ChipRef(cell, d, str(ard), str(lab), r, c, size, vf, hist.tolist()))
    log.info("split %s: %d chips from %s", split, len(refs), cfg["data"]["split"][split])
    return refs


def class_frequency(refs: list[ChipRef], codes: list[str]) -> dict[str, float]:
    h = np.sum([r.hist for r in refs], axis=0) if refs else np.zeros(len(codes))
    tot = max(h.sum(), 1)
    return {c: float(v / tot) for c, v in zip(codes, h)}


def make_sampler(refs: list[ChipRef], cfg: dict, num_samples: int, seed: int) -> WeightedRandomSampler:
    sc = cfg["data"].get("sampling") or {}
    codes = cfg["data"]["classes"]
    if not sc.get("balance", True):
        w = np.ones(len(refs))
    else:
        freq = class_frequency(refs, codes)
        cw = np.array([(1.0 / max(freq[c], 1e-6)) ** sc.get("power", 0.5) for c in codes])
        cw = cw / cw.min()
        H = np.array([r.hist for r in refs], np.float64)
        frac = H / np.maximum(H.sum(1, keepdims=True), 1)
        w = np.clip(frac @ cw, 1.0, sc.get("max_weight", 20.0))
    g = torch.Generator().manual_seed(seed)
    return WeightedRandomSampler(torch.as_tensor(w, dtype=torch.double), num_samples, replacement=True, generator=g)


# ----------------------------------------------------------------------------- normalisation
def compute_norm_stats(refs: list[ChipRef], cfg: dict, seed: int = 0) -> dict:
    """Per-channel mean/std over a random sample of valid pixels of the given (train) chips' dates."""
    rng = np.random.default_rng(seed)
    nmax = int(cfg["data"]["norm"].get("max_pixels_per_date", 20000))
    by_date = sorted({(r.cell_id, r.date, r.ard) for r in refs})
    samples = []
    for _, _, ard in by_date:
        with rasterio.open(ard) as s:
            a = s.read()
        valid = ~np.isin(a[10], SCL_INVALID) & np.all(a[:10] > 0, 0)
        rr, cc = np.nonzero(valid)
        if rr.size == 0:
            continue
        k = rng.choice(rr.size, min(nmax, rr.size), replace=False)
        refl = a[:10, rr[k], cc[k]].astype(np.float32)[:, :, None] / 10000.0
        samples.append(build_input(refl, cfg["data"]["bands"], cfg["data"].get("indices") or [])[:, :, 0])
    X = np.concatenate(samples, 1)
    return {"channels": channel_names(cfg), "mean": X.mean(1).tolist(), "std": (X.std(1) + 1e-6).tolist(),
            "clip_sigma": float(cfg["data"]["norm"].get("clip_sigma", 6.0)), "n_pixels": int(X.shape[1]),
            "n_dates": len(by_date), "reflectance_scale": 10000.0}


def normalize(x: np.ndarray, valid: np.ndarray, norm: dict) -> np.ndarray:
    m = np.asarray(norm["mean"], np.float32)[:, None, None]
    s = np.asarray(norm["std"], np.float32)[:, None, None]
    z = np.clip((x - m) / s, -norm["clip_sigma"], norm["clip_sigma"])
    z[:, ~valid] = 0.0
    return z.astype(np.float32)


def prepare_input(raw: np.ndarray, cfg: dict, norm: dict, rng: np.random.Generator | None = None,
                  aug: dict | None = None) -> tuple[np.ndarray, np.ndarray]:
    """raw uint16 [11,H,W] ARD window -> (normalised float32 [C,H,W], valid bool [H,W])."""
    valid = ~np.isin(raw[10], SCL_INVALID) & np.all(raw[:10] > 0, 0)
    refl = raw[:10].astype(np.float32) / 10000.0
    if aug and rng is not None and rng.random() < aug.get("p_radiometric", 0.5):
        g = 1 + rng.uniform(-aug.get("gain", 0), aug.get("gain", 0))
        gb = 1 + rng.uniform(-aug.get("gain", 0) / 2, aug.get("gain", 0) / 2, size=(10, 1, 1))
        off = rng.uniform(-aug.get("offset", 0), aug.get("offset", 0), size=(10, 1, 1))
        refl = refl * g * gb + off
        if aug.get("noise", 0):
            refl = refl + rng.normal(0, aug["noise"], refl.shape).astype(np.float32)
        refl = np.clip(refl, 1e-4, None).astype(np.float32)
    x = build_input(refl, cfg["data"]["bands"], cfg["data"].get("indices") or [])
    return normalize(x, valid, norm), valid


class SegChipDataset(Dataset):
    """Returns (x float32 [C,S,S], y int64 [S,S] class ids with 0 = ignore, meta index)."""

    def __init__(self, refs: list[ChipRef], cfg: dict, norm: dict, train: bool, cache: bool = True, seed: int = 0):
        self.refs, self.cfg, self.norm, self.train = refs, cfg, norm, train
        self.aug = cfg["data"].get("augment") if train else None
        self.seed = seed
        self._cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self.use_cache = cache and cfg["data"].get("cache", True)
        self._rng = np.random.default_rng(seed)
        if cache:
            n = len({r.ard for r in refs})
            log.info("will cache %d date rasters in RAM (uint16, ~%.1f GB)", n, n * 11 * 2 * 1.05e6 / 1e9)

    def __len__(self):
        return len(self.refs)

    def _read(self, r: ChipRef) -> tuple[np.ndarray, np.ndarray]:
        if self.use_cache:
            if r.ard not in self._cache:
                with rasterio.open(r.ard) as s:
                    a = s.read()
                with rasterio.open(r.label) as s:
                    lab = s.read(1)
                self._cache[r.ard] = (a, lab)
            a, lab = self._cache[r.ard]
            sl = (slice(r.row, r.row + r.size), slice(r.col, r.col + r.size))
            return a[(slice(None),) + sl], lab[sl]
        win = Window(r.col, r.row, r.size, r.size)
        with rasterio.open(r.ard) as s:
            a = s.read(window=win)
        with rasterio.open(r.label) as s:
            lab = s.read(1, window=win)
        return a, lab

    def __getitem__(self, i):
        r = self.refs[i]
        raw, lab = self._read(r)
        x, valid = prepare_input(raw, self.cfg, self.norm, self._rng if self.train else None, self.aug)
        y = lab.astype(np.int64).copy()
        y[~valid] = C.IGNORE
        if self.train and self.aug:
            if self.aug.get("hflip") and self._rng.random() < 0.5:
                x, y = x[:, :, ::-1], y[:, ::-1]
            if self.aug.get("vflip") and self._rng.random() < 0.5:
                x, y = x[:, ::-1], y[::-1]
            if self.aug.get("rot90"):
                k = int(self._rng.integers(4))
                x, y = np.rot90(x, k, (1, 2)), np.rot90(y, k)
        return torch.from_numpy(np.ascontiguousarray(x)), torch.from_numpy(np.ascontiguousarray(y)), i


def save_index(refs: list[ChipRef], path: Path) -> None:
    path.write_text(json.dumps([asdict(r) for r in refs]))


def dates_summary(refs: list[ChipRef]) -> dict:
    out: dict[str, dict] = {}
    for r in refs:
        d = out.setdefault(r.cell_id, {"dates": set(), "chips": 0})
        d["dates"].add(r.date)
        d["chips"] += 1
    return {k: {"n_dates": len(v["dates"]), "n_chips": v["chips"],
                "months": sorted({d[:7] for d in v["dates"]})} for k, v in out.items()}


__all__ = ["ChipRef", "SegChipDataset", "build_index", "check_split", "class_frequency", "class_ids",
           "channel_names", "compute_norm_stats", "make_sampler", "normalize", "prepare_input", "S2_BANDS",
           "date"]
