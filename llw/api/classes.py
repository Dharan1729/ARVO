"""Land-state classes for display (config/classes.yaml is the single source of truth)."""
from __future__ import annotations

from functools import lru_cache

import yaml

from llw.config import REPO_ROOT


@lru_cache
def classes() -> list[dict]:
    try:  # prefer the ml component's loader once it exists
        from llw.ml import classes as ml_classes  # type: ignore
        if hasattr(ml_classes, "load_classes"):
            return [dict(c) for c in ml_classes.load_classes()]
    except Exception:  # noqa: BLE001
        pass
    with open(REPO_ROOT / "config" / "classes.yaml") as f:
        return list(yaml.safe_load(f)["classes"])


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


@lru_cache
def lut() -> dict[int, tuple[int, int, int]]:
    return {int(c["id"]): hex_to_rgb(c["color"]) for c in classes()}
