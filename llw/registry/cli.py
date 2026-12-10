"""Registry command line.

    python -m llw.registry.cli all --scope pilot        # migrate + steps 1–6, idempotent
    python -m llw.registry.cli sources|cells|admin|reconcile|boundaries|export [--scope pilot|state]
    python -m llw.registry.cli reconcile --scope state --dry-run
    python -m llw.registry.cli admin --force                 # rebuild admin units

Every step records a ``pipeline_run`` (kind REGISTRY_*) with its stats; ``all`` additionally records a
REGISTRY_ALL run with per-step timings.
"""
from __future__ import annotations

import argparse
import json
import logging
import time

from sqlalchemy import text

from llw.config import REPO_ROOT
from llw.db import engine, finish_run, start_run
from llw.registry import admin, boundaries, cells, export, reconcile, sources

MIGRATION = REPO_ROOT / "db" / "migrations" / "002_registry.sql"


def migrate() -> dict:
    """Apply db/migrations/002_registry.sql (idempotent)."""
    with engine().begin() as c:
        c.exec_driver_sql(MIGRATION.read_text())
    return {"applied": MIGRATION.name}


def table_counts() -> dict:
    tables = ["data_source", "source_snapshot", "source_record", "admin_unit", "processing_cell", "asset",
              "asset_identifier", "asset_source_link", "asset_boundary", "legal_instrument"]
    with engine().connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in tables}


def run_all(scope: str = "pilot") -> dict:
    run_id = start_run("REGISTRY_ALL", {"scope": scope})
    out: dict = {"steps": {}}
    t_all = time.time()
    try:
        for name, fn in [("migrate", migrate), ("sources", sources.run), ("cells", cells.run), ("admin", admin.run),
                         ("reconcile", lambda: reconcile.run(scope)), ("boundaries", boundaries.run),
                         ("export", lambda: export.run(scope))]:
            t0 = time.time()
            res = fn()
            out["steps"][name] = {"seconds": round(time.time() - t0, 1), "result": res}
            logging.info("step %s done in %.1fs", name, time.time() - t0)
        out["table_counts"] = table_counts()
        out["seconds"] = round(time.time() - t_all, 1)
        finish_run(run_id, "OK", {"seconds": out["seconds"], "table_counts": out["table_counts"],
                                  "step_seconds": {k: v["seconds"] for k, v in out["steps"].items()}})
        return out
    except Exception as e:
        finish_run(run_id, "FAILED", {"error": repr(e)})
        raise


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m llw.registry.cli", description="Lake & Land Watch asset registry")
    ap.add_argument("step", choices=["all", "migrate", "sources", "cells", "admin", "reconcile", "boundaries",
                                     "export", "counts"])
    ap.add_argument("--scope", choices=["pilot", "state"], default="pilot")
    ap.add_argument("--dry-run", action="store_true", help="reconcile only: compute and report, write nothing")
    ap.add_argument("--force", action="store_true", help="admin only: rebuild admin units even if current")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.step == "all":
        res = run_all(a.scope)
    elif a.step == "reconcile":
        res = reconcile.run(a.scope, a.dry_run)
    elif a.step == "admin":
        res = admin.run(force=a.force)
    elif a.step == "export":
        res = export.run(a.scope)
    elif a.step == "counts":
        res = table_counts()
    else:
        res = {"migrate": migrate, "sources": sources.run, "cells": cells.run, "boundaries": boundaries.run}[a.step]()
    print(json.dumps(res, indent=1, default=str, ensure_ascii=False))


if __name__ == "__main__":
    main()
