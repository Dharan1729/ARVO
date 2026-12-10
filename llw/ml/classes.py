"""Land-state class definitions (single source of truth: config/classes.yaml).

Other components must import ids from here instead of hard-coding them.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from llw.config import REPO_ROOT

CLASSES_YAML = REPO_ROOT / "config" / "classes.yaml"


@dataclass(frozen=True)
class LandClass:
    id: int
    code: str
    name: str
    color: str


@dataclass(frozen=True)
class Taxonomy:
    ignore_index: int
    classes: tuple[LandClass, ...]
    trained_v1: tuple[str, ...]

    @property
    def codes(self) -> list[str]:
        return [c.code for c in self.classes]

    @property
    def num_ids(self) -> int:
        """Number of logits a model emits: max id + 1 (id 0 = ignore, never predicted)."""
        return max(c.id for c in self.classes) + 1

    def id_of(self, code: str) -> int:
        for c in self.classes:
            if c.code == code:
                return c.id
        raise KeyError(f"unknown class code {code!r}; known: {self.codes}")

    def code_of(self, cid: int) -> str:
        for c in self.classes:
            if c.id == cid:
                return c.code
        raise KeyError(cid)

    def ids(self, codes) -> list[int]:
        return [self.id_of(c) for c in codes]


@lru_cache
def load_taxonomy(path: str | Path | None = None) -> Taxonomy:
    d = yaml.safe_load(Path(path or CLASSES_YAML).read_text())
    cls = tuple(LandClass(int(c["id"]), c["code"], c["name"], c["color"]) for c in d["classes"])
    return Taxonomy(int(d.get("ignore_index", 0)), cls, tuple(d.get("trained_v1", [c.code for c in cls])))


# Convenience module-level ids (resolved from YAML, not hard-coded).
_T = load_taxonomy()
IGNORE = _T.ignore_index
W, WV, V, S, F, I = (_T.id_of(c) for c in ("W", "WV", "V", "S", "F", "I"))
