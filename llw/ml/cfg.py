"""Experiment configuration: YAML files in config/ml/, deep-merged over config/ml/_defaults.yaml,
then `--set a.b.c=value` CLI overrides (values parsed as YAML, e.g. `--set train.epochs=5`,
`--set model.encoder_weights=null`, `--set data.indices=[MNDWI,NDVI]`).

An experiment YAML may also declare `base: other.yaml` to inherit from another experiment.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from llw.config import REPO_ROOT

CFG_DIR = REPO_ROOT / "config" / "ml"
DEFAULTS = CFG_DIR / "_defaults.yaml"


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def set_path(cfg: dict, dotted: str, value: Any) -> None:
    keys = dotted.split(".")
    d = cfg
    for k in keys[:-1]:
        if k not in d or not isinstance(d[k], dict):
            d[k] = {}
        d = d[k]
    d[keys[-1]] = value


def get_path(cfg: dict, dotted: str, default=None):
    d = cfg
    for k in dotted.split("."):
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def apply_overrides(cfg: dict, overrides: list[str] | None) -> dict:
    cfg = copy.deepcopy(cfg)
    for ov in overrides or []:
        if "=" not in ov:
            raise ValueError(f"override must be key=value, got {ov!r}")
        k, v = ov.split("=", 1)
        set_path(cfg, k.strip(), yaml.safe_load(v))
    return cfg


def _resolve(path: Path) -> Path:
    path = Path(path)
    if not path.exists() and (CFG_DIR / path).exists():
        path = CFG_DIR / path
    if not path.exists() and (CFG_DIR / f"{path}.yaml").exists():
        path = CFG_DIR / f"{path}.yaml"
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def load_config(path: str | Path | None = None, overrides: list[str] | None = None, defaults: bool = True) -> dict:
    cfg = yaml.safe_load(DEFAULTS.read_text()) if defaults and DEFAULTS.exists() else {}
    if path is not None:
        p = _resolve(Path(path))
        exp = yaml.safe_load(p.read_text()) or {}
        if "base" in exp:
            cfg = load_config(p.parent / exp.pop("base"), None, defaults)
        cfg = deep_merge(cfg, exp)
        cfg.setdefault("name", p.stem)
    return apply_overrides(cfg, overrides)


def dump_config(cfg: dict, path: Path) -> None:
    Path(path).write_text(yaml.safe_dump(cfg, sort_keys=False))
