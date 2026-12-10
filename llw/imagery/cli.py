"""Imagery ingestion CLI.

  python -m llw.imagery.cli ingest --cells C01,C02 --sensor s2 --start 2019-01-01 --end 2026-10-31 --workers 12
  python -m llw.imagery.cli ingest --cells all --sensor s1 --start 2019-01-01 --end 2026-10-31 --months 6-11
  python -m llw.imagery.cli coreg  --cells all          # backfill co-registration tags/CSV for S2 ARD lacking them
  python -m llw.imagery.cli status                      # ARD counts per cell/sensor/year from the DB

Idempotent and resumable: a (cell, date) is skipped when its `cell_observation` row has the same
acquisition ids and the file's sha256 matches; a file written before a crash but not yet registered
is registered from its tags (no re-download); low-valid dates already in `_skipped.parquet` with the
same acquisition ids are not re-read. Every run is a `pipeline_run` (INGEST_S2 / INGEST_S1 / COREG_S2).
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import rasterio
from sqlalchemy import text

from llw.config import settings
from llw.db import finish_run, start_run, tx
from llw.grid import Cell
from llw.imagery import coreg as coreg_mod
from llw.imagery.common import (ard_dir, cells_by_id, ensure_processing_cells, rel_uri, sha256_file,
                                system_rx_bytes)
from llw.imagery.stac import Scene, record_acquisitions, search_s1, search_s2

log = logging.getLogger("llw.imagery.cli")

SKIP_LOG = "_skipped.parquet"
REF_MONTHS = (1, 2, 3, 4)          # dry season: clearest, most stable reference
REF_MIN_VALID = 0.98


# ------------------------------------------------------------------------------------ DB helpers

def existing_observations(cell_ids: list[str], sensor: str) -> dict[tuple[str, str], dict]:
    with tx() as c:
        rows = c.execute(text("SELECT cell_id, obs_date, acquisition_ids, ard_uri, ard_sha256, valid_fraction "
                              "FROM cell_observation WHERE collection=:s AND cell_id = ANY(:c)"),
                         {"s": sensor, "c": cell_ids}).mappings().all()
    return {(r["cell_id"], r["obs_date"].isoformat()): dict(r) for r in rows}


def upsert_observation(cell_id: str, obs_date: str, sensor: str, acq_ids: list[str], path: Path, sha: str,
                       bands: list[str], valid_fraction: float, run_id: str) -> None:
    with tx() as c:
        c.execute(text(
            "INSERT INTO cell_observation(cell_id, obs_date, collection, acquisition_ids, ard_uri, ard_sha256, bands, "
            "valid_fraction, run_id) VALUES (:c, :d, :s, :a, :u, :h, :b, :v, :r) "
            "ON CONFLICT (cell_id, obs_date, collection) DO UPDATE SET acquisition_ids=EXCLUDED.acquisition_ids, "
            "ard_uri=EXCLUDED.ard_uri, ard_sha256=EXCLUDED.ard_sha256, bands=EXCLUDED.bands, "
            "valid_fraction=EXCLUDED.valid_fraction, run_id=EXCLUDED.run_id"),
            {"c": cell_id, "d": obs_date, "s": sensor, "a": acq_ids, "u": rel_uri(path), "h": sha, "b": bands,
             "v": float(valid_fraction), "r": run_id})


# ------------------------------------------------------------------------------------ skip log

def load_skip_log(cell_id: str, sensor: str) -> pd.DataFrame:
    p = ard_dir(cell_id, sensor) / SKIP_LOG
    if p.exists():
        return pd.read_parquet(p)
    return pd.DataFrame(columns=["cell_id", "obs_date", "stac_collection", "acquisition_ids", "valid_fraction",
                                 "reason", "run_id", "logged_at"])


def merge_skip_log(cell_id: str, sensor: str, new_rows: list[dict], written_dates: set[str]) -> None:
    """Add skipped (cell, date) rows; drop dates that now have an ARD. Atomic write."""
    if not new_rows and not written_dates:
        return
    df = load_skip_log(cell_id, sensor)
    if new_rows:
        nd = pd.DataFrame(new_rows)
        df = pd.concat([df[~df.obs_date.isin(nd.obs_date)], nd], ignore_index=True)
    if written_dates:
        df = df[~df.obs_date.isin(written_dates)]
    p = ard_dir(cell_id, sensor) / SKIP_LOG
    tmp = p.with_suffix(".tmp")
    df.sort_values("obs_date").reset_index(drop=True).to_parquet(tmp, index=False)
    tmp.replace(p)


# ------------------------------------------------------------------------------------ file checks

def file_tags(path: Path) -> dict[str, str]:
    with rasterio.open(path) as src:
        return src.tags()


def parse_months(spec: str | None) -> set[int] | None:
    if not spec:
        return None
    out: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out |= set(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


# ------------------------------------------------------------------------------------ ingest

class Ingest:
    """One ingestion run over many cells for one sensor."""

    def __init__(self, cells: list[Cell], sensor: str, start: date, end: date, workers: int,
                 months: set[int] | None, force: bool, verify_sha: bool, ready_file: str | None):
        self.cells = cells
        self.cell_by_id = {c.cell_id: c for c in cells}
        self.sensor = sensor
        self.start, self.end = start, end
        self.workers = min(max(1, workers), 16)       # CONTRACTS §7: <= 16 concurrent COG readers
        self.months = months
        self.force = force
        self.verify_sha = verify_sha
        self.ready_file = ready_file
        self.stats: dict[str, Any] = defaultdict(int)
        self.stats["per_cell"] = defaultdict(lambda: defaultdict(int))
        self.stats["failures_sample"] = []
        self.valid_fractions: list[float] = []
        self.task_seconds: list[float] = []
        self.coreg_rows: dict[str, list] = defaultdict(list)
        self.skip_rows: dict[str, list] = defaultdict(list)
        self.written_dates: dict[str, set] = defaultdict(set)
        self.lock = threading.Lock()
        self.references: dict[str, Any] = {}

    # ---------------- discovery
    def discover(self) -> dict[str, list[Scene]]:
        out: dict[str, list[Scene]] = {}
        gap: dict[str, Any] = {}

        def one(cell: Cell):
            if self.sensor == "s2":
                sc, rep = search_s2(cell, self.start, self.end)
            else:
                sc, rep = search_s1(cell, self.start, self.end), {}
            return cell.cell_id, sc, rep

        with ThreadPoolExecutor(min(5, len(self.cells))) as ex:
            for cid, sc, rep in ex.map(one, self.cells):
                n_all = len(sc)
                if self.months:
                    sc = [s for s in sc if s.obs_date.month in self.months]
                out[cid] = sc
                gap[cid] = {str(y): v for y, v in rep.items()}
                self.stats["per_cell"][cid]["dates_found"] = n_all
                self.stats["per_cell"][cid]["dates_selected"] = len(sc)
                n = record_acquisitions(sc)
                self.stats["acquisitions_recorded"] += n
                log.info("%s %s: %d dates found, %d selected, %d acquisition rows upserted",
                         cid, self.sensor, n_all, len(sc), n)
        if self.sensor == "s2":
            self.stats["s2_gap_report"] = gap
        self.stats["dates_found"] = sum(v["dates_found"] for v in self.stats["per_cell"].values())
        return out

    # ---------------- plan (idempotency)
    def plan(self, scenes: dict[str, list[Scene]]) -> list[Scene]:
        existing = existing_observations(list(scenes), self.sensor)
        todo: list[Scene] = []
        for cid, scs in scenes.items():
            skipped = load_skip_log(cid, self.sensor)
            skip_map = dict(zip(skipped.obs_date, skipped.acquisition_ids))
            sdir = ard_dir(cid, self.sensor)
            for sc in scs:
                d = sc.obs_date.isoformat()
                ids = ",".join(sc.acquisition_ids)
                path = sdir / f"{d}.tif"
                pc = self.stats["per_cell"][cid]
                if self.force:
                    todo.append(sc)
                    continue
                row = existing.get((cid, d))
                if row and sorted(row["acquisition_ids"]) == sc.acquisition_ids and path.exists():
                    if not self.verify_sha or sha256_file(path) == row["ard_sha256"]:
                        pc["existing"] += 1
                        self.stats["existing"] += 1
                        continue
                    log.warning("%s %s: sha mismatch, rebuilding", cid, d)
                if path.exists() and not row:
                    try:
                        tg = file_tags(path)
                    except Exception:  # noqa: BLE001  — truncated file from a crash
                        tg = {}
                    if tg.get("acquisition_ids") == ids and "valid_fraction" in tg:
                        upsert_observation(cid, d, self.sensor, sc.acquisition_ids, path, sha256_file(path),
                                           self._bands(), float(tg["valid_fraction"]), self.run_id)
                        pc["registered_from_file"] += 1
                        self.stats["registered_from_file"] += 1
                        continue
                if skip_map.get(d) == ids and not path.exists():
                    pc["known_skipped"] += 1
                    self.stats["known_skipped"] += 1
                    continue
                todo.append(sc)
        return todo

    def _bands(self) -> list[str]:
        from llw.imagery import s1_ard, s2_ard
        return s2_ard.BANDS if self.sensor == "s2" else s1_ard.BANDS

    # ---------------- coreg reference (S2)
    def ensure_references(self, scenes: dict[str, list[Scene]]) -> None:
        """Pick (once, persisted) a clear dry-season reference date per cell; cells in parallel."""
        with ThreadPoolExecutor(min(5, max(1, len(scenes)))) as ex:
            for cid, ref in zip(scenes, ex.map(lambda kv: self._reference_for(*kv), scenes.items())):
                if ref is not None:
                    self.references[cid] = ref

    def _reference_for(self, cid: str, scs: list[Scene]):
        from llw.imagery.s2_ard import C1_COLLECTION, build_s2_ard
        sdir = ard_dir(cid, "s2")
        ref = coreg_mod.load_reference(sdir)
        if ref is not None:
            return ref
        cands = [s for s in scs if s.obs_date.month in REF_MONTHS and s.collection == C1_COLLECTION]
        cands.sort(key=lambda s: (max(i.properties.get("eo:cloud_cover") or 100 for i in s.items),
                                  -s.obs_date.toordinal()))
        best: tuple[float, Scene] | None = None
        for sc in cands[:6]:
            path = sdir / f"{sc.obs_date.isoformat()}.tif"
            tg = file_tags(path) if path.exists() else {}
            if tg.get("acquisition_ids") == ",".join(sc.acquisition_ids):
                vf = float(tg["valid_fraction"])
            else:
                r = build_s2_ard(self.cell_by_id[cid], sc, reference=None)
                self._on_result(r)
                vf = r.valid_fraction if r.status == "written" else 0.0
            if best is None or vf > best[0]:
                best = (vf, sc)
            if vf >= REF_MIN_VALID:
                break
        if best is None or best[0] <= 0:
            log.warning("%s: no dry-season reference available; coreg disabled for this run", cid)
            return None
        ref = coreg_mod.save_reference(sdir, best[1].obs_date.isoformat(), best[0],
                                       f"lowest-cloud Jan-Apr {C1_COLLECTION} date with valid>={REF_MIN_VALID}")
        log.info("%s: coreg reference date %s (valid %.3f)", cid, ref.date, best[0])
        return ref

    # ---------------- result handling
    def _on_result(self, r) -> None:
        with self.lock:
            self._on_result_locked(r)

    def _on_result_locked(self, r) -> None:
        cid = r.cell_id
        pc = self.stats["per_cell"][cid]
        self.task_seconds.append(r.seconds)
        if r.status == "written":
            upsert_observation(cid, r.obs_date, self.sensor, r.acquisition_ids, r.path, r.sha256, self._bands(),
                               r.valid_fraction, self.run_id)
            pc["ard_written"] += 1
            self.stats["ard_written"] += 1
            self.stats["bytes_written"] += r.bytes_written
            self.valid_fractions.append(r.valid_fraction)
            self.written_dates[cid].add(r.obs_date)
            co = getattr(r, "coreg", None)
            if co is not None:
                self.coreg_rows[cid].append(co)
            if getattr(r, "offset_overrides", 0):
                self.stats["boa_offset_detector_disagreements"] += r.offset_overrides
            for k, v in (getattr(r, "extra", None) or {}).items():
                self.stats[k] += v
            if self.sensor == "s2":
                self.stats["mosaic_dates_from_" + r.collection] += 1
            self.stats["clipped_nonpositive_pixels"] += getattr(r, "clipped", 0)
        elif r.status == "skipped":
            pc["skipped_low_valid"] += 1
            self.stats["skipped_low_valid"] += 1
            self.skip_rows[cid].append({
                "cell_id": cid, "obs_date": r.obs_date, "stac_collection": r.collection,
                "acquisition_ids": ",".join(r.acquisition_ids), "valid_fraction": float(r.valid_fraction),
                "reason": "scl_valid_fraction<0.05" if self.sensor == "s2" else "no finite pixels",
                "run_id": self.run_id, "logged_at": datetime.now(timezone.utc).isoformat()})
        else:
            pc["failures"] += 1
            self.stats["failures"] += 1
            if len(self.stats["failures_sample"]) < 30:
                self.stats["failures_sample"].append(f"{cid} {r.obs_date}: {r.error}")

    def _flush(self) -> None:
        for cid in list(self.cell_by_id):
            sensor_dir = ard_dir(cid, self.sensor)
            if self.skip_rows.get(cid) or self.written_dates.get(cid):
                merge_skip_log(cid, self.sensor, self.skip_rows.pop(cid, []), self.written_dates.get(cid, set()))
            if self.coreg_rows.get(cid):
                coreg_mod.update_csv(sensor_dir, self.coreg_rows.pop(cid))

    # ---------------- run
    def run(self) -> dict:
        params = {"cells": [c.cell_id for c in self.cells], "sensor": self.sensor, "start": self.start,
                  "end": self.end, "workers": self.workers, "months": sorted(self.months) if self.months else None,
                  "force": self.force}
        self.run_id = start_run(f"INGEST_{self.sensor.upper()}", params)
        log.info("run %s started: %s", self.run_id, params)
        t0, rx0 = time.time(), system_rx_bytes()
        status = "FAILED"
        try:
            ensure_processing_cells(self.cells)
            scenes = self.discover()
            self.stats["discovery_s"] = round(time.time() - t0, 1)
            if self.sensor == "s2":
                self.ensure_references(scenes)
            todo = self.plan(scenes)
            self.stats["tasks"] = len(todo)
            log.info("%d (cell,date) tasks to process (%d existing, %d known-skipped, %d registered from file)",
                     len(todo), self.stats["existing"], self.stats["known_skipped"], self.stats["registered_from_file"])
            self._execute(todo)
            self._flush()
            if self.sensor == "s2":
                n = backfill_coreg(self.cells, self.run_id)
                self.stats["coreg_backfilled"] = n
            status = "OK" if self.stats["failures"] == 0 else "PARTIAL"
        except KeyboardInterrupt:
            status = "INTERRUPTED"
            raise
        finally:
            try:
                self._flush()
            except Exception as e:  # noqa: BLE001
                log.error("flush failed: %s", e)
            wall = time.time() - t0
            rx1 = system_rx_bytes()
            vf = np.array(self.valid_fractions) if self.valid_fractions else np.array([np.nan])
            ts = np.array(self.task_seconds) if self.task_seconds else np.array([np.nan])
            self.stats.update({
                "wall_s": round(wall, 1),
                "net_rx_bytes_machine": (rx1 - rx0) if (rx0 is not None and rx1 is not None) else None,
                "net_rx_MBps_machine": round((rx1 - rx0) / 1e6 / wall, 2) if (rx0 and rx1 and wall > 0) else None,
                "task_seconds_mean": float(np.nanmean(ts)), "task_seconds_p50": float(np.nanmedian(ts)),
                "task_seconds_p95": float(np.nanpercentile(ts, 95)),
                "tasks_per_minute": round(len(self.task_seconds) / wall * 60, 2) if wall > 0 else None,
                "valid_fraction_quantiles": {q: float(np.nanquantile(vf, q)) for q in (0, .1, .25, .5, .75, .9, 1)},
            })
            self.stats["per_cell"] = {k: dict(v) for k, v in self.stats["per_cell"].items()}
            finish_run(self.run_id, status, _json_safe(dict(self.stats)))
            log.info("run %s %s: %s", self.run_id, status,
                     {k: v for k, v in self.stats.items() if k not in ("per_cell", "s2_gap_report", "failures_sample")})
        if self.ready_file and status in ("OK", "PARTIAL"):
            write_ready(self.ready_file, self.sensor, self.cells, self.start, self.end, self.stats, self.run_id, status)
        return dict(self.stats)

    def _execute(self, todo: list[Scene]) -> None:
        from llw.imagery.s1_ard import build_s1_ard
        from llw.imagery.s2_ard import build_s2_ard

        def task(sc: Scene):
            cell = self.cell_by_id[sc.cell_id]
            if self.sensor == "s2":
                return build_s2_ard(cell, sc, reference=self.references.get(sc.cell_id))
            return build_s1_ard(cell, sc)

        n, done, t0 = len(todo), 0, time.time()
        # bounded submission keeps memory flat (each task holds ~100 MB of arrays at peak)
        it = iter(todo)
        with ThreadPoolExecutor(self.workers, thread_name_prefix="ard") as ex:
            pending = set()
            for _ in range(self.workers * 2):
                sc = next(it, None)
                if sc is None:
                    break
                pending.add(ex.submit(task, sc))
            while pending:
                try:
                    fin, pending = wait(pending, return_when=FIRST_COMPLETED)
                except KeyboardInterrupt:
                    for f in pending:
                        f.cancel()          # queued tasks dropped; running ones finish (files are atomic)
                    raise
                for f in fin:
                    self._on_result(f.result())
                    done += 1
                    sc = next(it, None)
                    if sc is not None:
                        pending.add(ex.submit(task, sc))
                if done % 25 == 0 or not pending:
                    el = time.time() - t0
                    rate = done / el if el else 0
                    log.info("progress %d/%d (%.1f/min, ETA %.0f min) written=%d skipped=%d failed=%d",
                             done, n, rate * 60, (n - done) / rate / 60 if rate else -1, self.stats["ard_written"],
                             self.stats["skipped_low_valid"], self.stats["failures"])
                if done % 100 == 0:
                    self._flush()


def _json_safe(o):
    """Replace NaN/inf (invalid in JSONB) with None, recursively."""
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if isinstance(o, np.generic):
        return _json_safe(o.item())
    return o


def write_ready(name: str, sensor: str, cells: list[Cell], start: date, end: date, stats: dict, run_id: str,
                status: str) -> None:
    """Touch `data/ard/{name}` with ARD counts (from the DB) so downstream components can start."""
    with tx() as c:
        rows = c.execute(text(
            "SELECT cell_id, extract(year from obs_date)::int y, count(*) n, round(avg(valid_fraction)::numeric,3) vf "
            "FROM cell_observation WHERE collection=:s AND cell_id=ANY(:c) AND obs_date BETWEEN :a AND :b "
            "GROUP BY 1,2 ORDER BY 1,2"), {"s": sensor, "c": [x.cell_id for x in cells], "a": start, "b": end}).all()
    lines = [f"# {name}: {sensor.upper()} ARD ready  run_id={run_id} status={status}",
             f"# range {start}..{end}  generated {datetime.now(timezone.utc).isoformat()}",
             "cell_id,year,ard_count,mean_valid_fraction"]
    lines += [f"{r.cell_id},{r.y},{r.n},{r.vf}" for r in rows]
    for cid in [x.cell_id for x in cells]:
        sk = load_skip_log(cid, sensor)
        sk = sk[(sk.obs_date >= start.isoformat()) & (sk.obs_date <= end.isoformat())]
        lines.append(f"# {cid} skipped_low_valid={len(sk)}")
    lines.append(f"# failures={stats.get('failures', 0)}")
    p = settings().data_dir / "ard" / name
    p.write_text("\n".join(lines) + "\n")
    log.info("wrote %s", p)


# ------------------------------------------------------------------------------------ coreg backfill

def backfill_coreg(cells: list[Cell], run_id: str | None = None, workers: int = 8) -> int:
    """Measure + tag S2 ARD files lacking coreg tags (e.g. those built before the reference existed).
    Rewrites the COG with merged tags and updates ard_sha256 in cell_observation."""
    from llw.imagery.s2_ard import BANDS, write_cog
    total = 0
    for cell in cells:
        sdir = ard_dir(cell.cell_id, "s2")
        ref = coreg_mod.load_reference(sdir)
        if ref is None:
            continue
        files = sorted(sdir.glob("????-??-??.tif"))

        def one(p: Path):
            with rasterio.open(p) as src:
                tags = src.tags()
                if tags.get("coreg_ref_date") == ref.date:
                    return None
                arr = src.read()
            from llw.imagery.s2_ard import valid_mask
            v = valid_mask(arr[-1], arr[:-1])
            rb, rv = ref.arrays()
            res = coreg_mod.measure_shift(rb, rv, arr[BANDS.index("B08")], v, p.stem, ref.date)
            tags.update(res.tags())
            write_cog(p, arr, cell, BANDS, nodata=0, tags=tags)
            sha = sha256_file(p)
            with tx() as c:
                c.execute(text("UPDATE cell_observation SET ard_sha256=:h WHERE cell_id=:c AND obs_date=:d "
                               "AND collection='s2'"), {"h": sha, "c": cell.cell_id, "d": p.stem})
            return res

        with ThreadPoolExecutor(workers) as ex:
            results = [r for r in ex.map(one, files) if r is not None]
        coreg_mod.update_csv(sdir, results)
        total += len(results)
        if results:
            log.info("%s: coreg backfilled for %d files", cell.cell_id, len(results))
    return total


# ------------------------------------------------------------------------------------ status

def status() -> None:
    with tx() as c:
        df = pd.DataFrame(c.execute(text(
            "SELECT collection sensor, cell_id, extract(year from obs_date)::int AS year, count(*) n, "
            "round(avg(valid_fraction)::numeric,3) mean_valid FROM cell_observation GROUP BY 1,2,3 ORDER BY 1,2,3")).all())
    if df.empty:
        print("no cell_observation rows")
        return
    print(df.pivot_table(index=["sensor", "year"], columns="cell_id", values="n", fill_value=0).to_string())


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m llw.imagery.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ing = sub.add_parser("ingest", help="discover + build ARD")
    ing.add_argument("--cells", default="all", help="comma list or 'all'")
    ing.add_argument("--sensor", choices=["s2", "s1"], required=True)
    ing.add_argument("--start", type=date.fromisoformat, required=True)
    ing.add_argument("--end", type=date.fromisoformat, required=True)
    ing.add_argument("--workers", type=int, default=12)
    ing.add_argument("--months", default=None, help="e.g. '6-11' or '1,2,3' to restrict calendar months")
    ing.add_argument("--force", action="store_true", help="rebuild even if ARD exists")
    ing.add_argument("--no-verify-sha", action="store_true", help="trust DB sha without re-hashing files")
    ing.add_argument("--ready-file", default=None, help="touch data/ard/<name> with counts when done")
    cg = sub.add_parser("coreg", help="backfill co-registration QA for S2 ARD")
    cg.add_argument("--cells", default="all")
    sub.add_parser("status")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    import signal

    def _term(*_):
        raise KeyboardInterrupt("SIGTERM")
    signal.signal(signal.SIGTERM, _term)     # clean INTERRUPTED pipeline_run + flushed logs on kill
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("rasterio").setLevel(logging.WARNING)
    if a.cmd == "status":
        return status()
    cells = cells_by_id(None if a.cells == "all" else a.cells.split(","))
    if a.cmd == "coreg":
        run_id = start_run("COREG_S2", {"cells": [c.cell_id for c in cells]})
        n = backfill_coreg(cells, run_id)
        finish_run(run_id, "OK", {"files_measured": n})
        return
    Ingest(cells, a.sensor, a.start, a.end, a.workers, parse_months(a.months), a.force,
           not a.no_verify_sha, a.ready_file).run()


if __name__ == "__main__":
    main()
