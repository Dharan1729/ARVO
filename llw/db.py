"""Database access helpers shared by all components."""
from __future__ import annotations

import hashlib
import json
import subprocess
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from llw.config import REPO_ROOT, settings


@lru_cache
def engine() -> Engine:
    return create_engine(settings().db_url, pool_pre_ping=True, future=True)


@contextmanager
def tx(actor: str | None = None):
    """Transaction; optionally sets `llw.actor` so DB audit triggers record who acted."""
    with engine().begin() as conn:
        if actor:
            conn.execute(text("SELECT set_config('llw.actor', :a, true)"), {"a": actor})
        yield conn


def code_version() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT,
                                       stderr=subprocess.DEVNULL).decode().strip()
    except Exception:  # noqa: BLE001  — not a git checkout
        return "nogit-" + hashlib.sha1(str(sorted(p.stat().st_mtime for p in (REPO_ROOT / "llw").rglob("*.py"))).encode()).hexdigest()[:10]


def start_run(kind: str, params: dict | None = None, model_version_id: str | None = None) -> str:
    params = params or {}
    ph = hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()
    with tx() as c:
        return str(c.execute(text(
            "INSERT INTO pipeline_run(kind, code_version, model_version_id, params, params_sha256) "
            "VALUES (:k, :v, :m, CAST(:p AS jsonb), :h) RETURNING run_id"),
            {"k": kind, "v": code_version(), "m": model_version_id, "p": json.dumps(params, default=str), "h": ph}).scalar())


def finish_run(run_id: str, status: str = "OK", stats: dict | None = None) -> None:
    with tx() as c:
        c.execute(text("UPDATE pipeline_run SET finished_at=now(), status=:s, stats=CAST(:st AS jsonb) WHERE run_id=:r"),
                  {"s": status, "st": json.dumps(stats or {}, default=str), "r": run_id})
