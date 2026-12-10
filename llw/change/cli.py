"""Change-engine CLI.

    python -m llw.change.cli baseline    --cells C01,C02 --mode index
    python -m llw.change.cli replay      --cells C01 --mode index --from 2023-01 --to 2026-10
    python -m llw.change.cli close-month --month 2026-10 --mode index
    python -m llw.change.cli evidence    --cells C01 [--force]
    python -m llw.change.cli status      # cache / baseline / input readiness per cell

Options: --include-draft (also DRAFT assets), --shadow (candidates only: no alerts / observations / month status;
use for the ML-vs-index comparison), --workers N (cells in parallel, default config run.max_workers),
--config path, --no-db (files only, for dry runs).

Every command wraps the work in start_run/finish_run (pipeline_run kinds BASELINE, CHANGE, MONTHLY_CLOSE,
EVIDENCE) with per-cell stats; one process per cell (spawn) so memory stays bounded (~1–2 GB per cell).
"""
from __future__ import annotations

import argparse
import json
import logging
import multiprocessing as mp
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date

from llw.change.config import load_config
from llw.change.pipeline import Options

log = logging.getLogger("llw.change.cli")


def _month(s: str) -> date:
    y, m = s.split("-")[:2]
    return date(int(y), int(m), 1)


def _cells(arg: str | None) -> list[str]:
    from llw.grid import load_pilot_cells
    allc = [c.cell_id for c in load_pilot_cells()]
    if not arg:
        return allc
    want = [x.strip() for x in arg.split(",") if x.strip()]
    bad = [w for w in want if w not in allc]
    if bad:
        raise SystemExit(f"unknown cells {bad}; known {allc}")
    return want


def _work(cmd: str, cell: str, opt: Options, a: dict) -> dict:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {cell} %(name)s %(levelname)s %(message)s")
    from llw.change import pipeline as P
    t0 = time.time()
    try:
        if cmd == "baseline":
            st = P.baseline_cell(cell, opt)
        elif cmd in ("replay", "close-month"):
            st = P.replay_cell(cell, a["from"], a["to"], opt)
        elif cmd == "evidence":
            st = _evidence(cell, opt, a["force"])
        else:
            raise ValueError(cmd)
        st["ok"] = True
    except Exception as e:  # noqa: BLE001
        st = {"cell": cell, "ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-3000:]}
    st["elapsed_s"] = round(time.time() - t0, 1)
    return st


def _evidence(cell_id: str, opt: Options, force: bool) -> dict:
    from llw.change import pipeline as P
    from llw.change.baseline import Baseline, baseline_dir
    from llw.change.evidence import evidence_cell
    from llw.change.io import CellCache, cache_dir
    cfg = load_config(opt.config_path, opt.mode, opt.overrides)
    cell = P.get_cell(cell_id)
    geo = P.prepare(cell, cfg, opt)
    cache = CellCache(cache_dir(cell_id, opt.data_dir))
    bl = Baseline.load(baseline_dir(cell_id, cfg.engine_key, opt.data_dir) / "baseline.npz")
    return evidence_cell(cell_id, cfg, geo, cache, bl, force, opt.run_id, opt.data_dir)


def _model_versions(cells: list[str]) -> list[str]:
    """Model versions of the ML land-state products the cells read (most-used first)."""
    try:
        from sqlalchemy import text
        from llw.db import engine
        with engine().connect() as c:
            return [str(r[0]) for r in c.execute(text("""
                SELECT model_version_id FROM cell_product WHERE product = 'landstate' AND cell_id = ANY(:c)
                  AND model_version_id IS NOT NULL GROUP BY 1 ORDER BY count(*) DESC"""), {"c": cells})]
    except Exception:  # noqa: BLE001  — provenance is best effort; never block a run
        log.warning("could not look up model versions for %s", cells, exc_info=True)
        return []


def status() -> int:
    from llw.change.baseline import baseline_dir
    from llw.change.io import CellCache, ard_dir, cache_dir, list_dates
    from llw.config import settings
    from llw.grid import load_pilot_cells
    dd = settings().data_dir
    print("markers:", {m: (dd / "ard" / m).exists() for m in ("READY_2021_S2", "READY_S2_ALL", "READY_S1_ALL")})
    for c in load_pilot_cells():
        s2 = list_dates(ard_dir(c.cell_id, "s2"))
        s1 = list_dates(ard_dir(c.cell_id, "s1"))
        prod = list((dd / "products" / c.cell_id / "s2").glob("*_landstate.tif")) \
            if (dd / "products" / c.cell_id / "s2").exists() else []
        cache = CellCache(cache_dir(c.cell_id))
        bls = sorted(p.name for p in (dd / "baselines" / c.cell_id).glob("*")) if (dd / "baselines" / c.cell_id).exists() else []
        print(f"{c.cell_id}: S2 {len(s2)} ({s2[0][0] if s2 else '-'}..{s2[-1][0] if s2 else '-'})  S1 {len(s1)}  "
              f"ML products {len(prod)}  cache dates {len(cache.s2_dates)}  baselines {bls}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llw.change.cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["baseline", "replay", "close-month", "evidence", "status"])
    ap.add_argument("--cells")
    ap.add_argument("--mode", choices=["index", "ml"])
    ap.add_argument("--from", dest="from_", default="2023-01")
    ap.add_argument("--to", default=None)
    ap.add_argument("--month")
    ap.add_argument("--include-draft", action="store_true")
    ap.add_argument("--shadow", action="store_true", help="candidates only (no alerts/observations/status)")
    ap.add_argument("--no-db", action="store_true")
    ap.add_argument("--force", action="store_true", help="evidence: regenerate existing")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--config")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if args.command == "status":
        return status()
    cfg = load_config(args.config, args.mode)
    cells = _cells(args.cells)
    today = date.today()
    a: dict = {"force": args.force}
    if args.command == "close-month":
        m = _month(args.month) if args.month else date(today.year - (today.month == 1), (today.month - 2) % 12 + 1, 1)
        a["from"] = a["to"] = m
    elif args.command == "replay":
        a["from"] = _month(args.from_)
        a["to"] = _month(args.to) if args.to else date(today.year, today.month, 1)
    kind = {"baseline": "BASELINE", "replay": "CHANGE", "close-month": "MONTHLY_CLOSE", "evidence": "EVIDENCE"}[args.command]
    params = {"command": args.command, "cells": cells, "mode": cfg.mode, "engine_key": cfg.engine_key,
              "from": str(a.get("from")), "to": str(a.get("to")), "shadow": args.shadow,
              "include_draft": args.include_draft, "config": cfg.d}
    run_id = None
    if not args.no_db:
        from llw.db import start_run
        mv = _model_versions(cells) if cfg.mode == "ml" else []
        if mv:
            params["model_version_ids"] = mv     # provenance (QA M8): which segmentation model produced the inputs
        run_id = start_run(kind, params, model_version_id=mv[0] if len(mv) == 1 else None)
    opt = Options(mode=cfg.mode, include_draft=args.include_draft, publish=not args.shadow, use_db=not args.no_db,
                  run_id=run_id, config_path=args.config)
    workers = max(1, min(len(cells), args.workers or int(cfg["run"]["max_workers"])))
    results: list[dict] = []
    t0 = time.time()
    if workers == 1:
        for c in cells:
            results.append(_work(args.command, c, opt, a))
            log.info("%s done: ok=%s", c, results[-1].get("ok"))
    else:
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
            futs = {ex.submit(_work, args.command, c, opt, a): c for c in cells}
            for f in as_completed(futs):
                results.append(f.result())
                log.info("%s done: ok=%s", futs[f], results[-1].get("ok"))
    ok = [r for r in results if r.get("ok")]
    st = "OK" if len(ok) == len(results) else ("PARTIAL" if ok else "FAILED")
    summary = {"cells": {r["cell"]: r for r in results}, "elapsed_s": round(time.time() - t0, 1),
               "engine_key": cfg.engine_key}
    if run_id:
        from llw.db import finish_run
        finish_run(run_id, st, summary)
    for r in results:
        if not r.get("ok"):
            log.error("%s FAILED: %s\n%s", r["cell"], r.get("error"), r.get("trace", ""))
    brief = {r["cell"]: {k: r.get(k) for k in ("ok", "elapsed_s", "alerts_new", "tracks", "observation_rows",
                                                "n_read_errors", "error") if k in r} for r in results}
    print(json.dumps({"run_id": run_id, "status": st, "engine_key": cfg.engine_key, "cells": brief}, indent=1,
                     default=str))
    return 0 if st == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
