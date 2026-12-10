"""Change-engine configuration: `config/change.yaml` + overrides, hashed into an engine key."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from llw.config import REPO_ROOT, settings

CHANGE_YAML = REPO_ROOT / "config" / "change.yaml"
ENGINE_VERSION = "2"   # bump when algorithm semantics change without a config change
# 2 (2026-12): zone by largest area share, inside-area-weighted severity/ranking, one track per alert, resolved
#   alerts frozen, reverted summaries, provisional flag kept for reverted provisional alerts (see README "Changes")

CHANGE_TYPES = ("FILL", "BUILT", "AGRI_INGRESS", "WATER_LOSS")
ZONES = ("INSIDE_GOVERNING", "BOUNDARY_UNCERTAIN", "INSIDE_BUFFER", "ADJACENT_OUTER", "OUTSIDE")


def _merge(a: dict, b: dict) -> dict:
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class ChangeConfig:
    """Thin wrapper over the YAML dict with typed accessors used throughout the engine."""

    def __init__(self, d: dict, mode: str | None = None):
        self.d = d
        self.mode = mode or d.get("mode", "index")
        if self.mode not in ("index", "ml"):
            raise ValueError(f"mode must be index|ml, got {self.mode!r}")

    # dict-style section access: cfg["detect"]["mmu_px"]
    def __getitem__(self, k: str) -> Any:
        return self.d[k]

    @property
    def engine_key(self) -> str:
        """Versioned identity of a run configuration: mode + hash(config + engine version)."""
        body = json.dumps({"v": ENGINE_VERSION, "mode": self.mode, "cfg": {k: v for k, v in self.d.items()
                           if k not in ("run", "evidence", "cache", "mode")}}, sort_keys=True, default=str)
        return f"{self.mode}-{hashlib.sha256(body.encode()).hexdigest()[:8]}"

    @property
    def ref_start(self) -> date:
        return date.fromisoformat(str(self.d["baseline"]["ref_start"]))

    @property
    def ref_end(self) -> date:
        return date.fromisoformat(str(self.d["baseline"]["ref_end"]))

    def collection(self, sensor: str) -> str:
        c = self.d.get("collections", {}).get(sensor)
        if c:
            return c
        s = settings()
        return s.stac_s2_collection if sensor == "s2" else s.stac_s1_collection

    def as_params(self) -> dict:
        return {"mode": self.mode, "engine_key": self.engine_key, "config": self.d}


def load_config(path: str | Path | None = None, mode: str | None = None,
                overrides: dict | None = None) -> ChangeConfig:
    d = yaml.safe_load(Path(path or CHANGE_YAML).read_text())
    if overrides:
        d = _merge(d, overrides)
    return ChangeConfig(d, mode=mode)
