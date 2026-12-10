"""Cell-level orchestration used by the CLI (one process per cell)."""
from __future__ import annotations

import json
import logging
import pickle
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from llw.change import observe as OB
from llw.change.alerts import cleanup_for_rerun, plan_alerts, upsert_candidates, write_alerts, write_asset_months
from llw.change.baseline import Baseline, asset_baseline_stats, baseline_dir, compute_baseline, write_rasters
from llw.change.config import ChangeConfig, load_config
from llw.change.detect import Detector, MonthResult, Track, polygonize
from llw.change.io import (CellCache, CellGeometry, build_cache, build_geometry, cache_dir, list_dates, ard_dir,
                           load_assets, month_of, month_range, next_month, to_wgs84)
from llw.config import settings
from llw.grid import Cell, load_pilot_cells

log = logging.getLogger("llw.change.pipeline")


@dataclass
class Options:
    mode: str = "index"
    include_draft: bool = False
    publish: bool = True               # write observations / alerts / month status (False = shadow: candidates only)
    use_db: bool = True
    run_id: str | None = None
    config_path: str | None = None
    overrides: dict = field(default_factory=dict)
    data_dir: Path | None = None


def get_cell(cell_id: str) -> Cell:
    for c in load_pilot_cells():
        if c.cell_id == cell_id:
            return c
    raise KeyError(f"unknown cell {cell_id}")


def prepare(cell: Cell, cfg: ChangeConfig, opt: Options, assets=None) -> CellGeometry:
    assets = assets if assets is not None else load_assets(cell, cfg, opt.include_draft)
    if not assets:
        raise RuntimeError(f"{cell.cell_id}: no assets to monitor (registry empty or none MONITORED; "
                           "use --include-draft for DRAFT assets)")
    return build_geometry(cell, assets, cfg)


def _tx(opt: Options):
    from llw.db import tx
    return tx(actor="llw.change")


# ------------------------------------------------------------------ baseline
def baseline_cell(cell_id: str, opt: Options) -> dict:
    t0 = time.time()
    cfg = load_config(opt.config_path, opt.mode, opt.overrides)
    cell = get_cell(cell_id)
    geo = prepare(cell, cfg, opt)
    cache, cst = build_cache(geo, cfg, opt.data_dir, with_ml=True)
    if not cache.s2_dates:
        raise RuntimeError(f"{cell_id}: no S2 ARD under {ard_dir(cell_id, 's2', opt.data_dir)}")
    t1 = time.time()
    bl, bst = compute_baseline(geo, cache, cfg)
    out = baseline_dir(cell_id, cfg.engine_key, opt.data_dir)
    bl.save(out / "baseline.npz")
    uris = write_rasters(geo, bl, out)
    astats = asset_baseline_stats(geo, bl, cache, cfg.mode)
    (out / "assets").mkdir(exist_ok=True)
    for code, s in astats.items():
        (out / "assets" / f"{code}.json").write_text(json.dumps(s, indent=1))
    (out / "meta.json").write_text(json.dumps({"engine_key": cfg.engine_key, "aoi_hash": geo.aoi_hash(),
                                               "cache_key": cache.meta["key"], "geometry": geo.stats,
                                               "baseline": bst, "config": cfg.d}, indent=1, default=str))
    t2 = time.time()
    nobs = 0
    if opt.use_db:
        with _tx(opt) as c:
            _write_baseline_rows(c, geo, bl, astats, uris, cfg, opt.run_id)
        if opt.publish:
            nobs = _write_observations(geo, cache, cfg, opt, None, None)
    return {"cell": cell_id, "engine_key": cfg.engine_key, "cache": {k: v for k, v in cst.items() if k != "read_errors"},
            "read_errors": cst["read_errors"][:20], "n_read_errors": len(cst["read_errors"]), "geometry": geo.stats,
            "baseline": bst, "observation_rows": nobs,
            "timing_s": {"cache": round(t1 - t0, 1), "baseline": round(t2 - t1, 1), "db": round(time.time() - t2, 1)}}


def _write_baseline_rows(c, geo, bl: Baseline, astats, uris, cfg, run_id):
    from sqlalchemy import text
    import shapely
    q = text("""
        INSERT INTO baseline (asset_id, run_id, period_start, period_end, seasonal_envelope_uri, reference_state_uri,
                              max_extent, stats, engine_key)
        VALUES (CAST(:a AS uuid), CAST(:r AS uuid), :ps, :pe, :env, :ref,
                CASE WHEN CAST(:wkb AS text) IS NULL THEN NULL ELSE ST_Multi(ST_GeomFromWKB(decode(CAST(:wkb AS text),'hex'),4326)) END,
                CAST(:st AS jsonb), :ek)
        ON CONFLICT (asset_id, run_id) DO UPDATE SET stats = EXCLUDED.stats, max_extent = EXCLUDED.max_extent""")
    rel = lambda p: str(Path(p).resolve().relative_to(settings().data_dir.resolve())) \
        if str(Path(p).resolve()).startswith(str(settings().data_dir.resolve())) else str(p)  # noqa: E731
    params = []
    for a in geo.assets:
        pos = a.aoi_pos[bl.max_extent[a.aoi_pos]]
        wkb = None
        if pos.size:
            g = to_wgs84(polygonize(geo, pos).simplify(5.0), geo.cell)
            if g.geom_type == "Polygon":
                g = shapely.MultiPolygon([g])
            wkb = shapely.to_wkb(g, hex=True) if not g.is_empty else None
        params.append({"a": a.info.asset_id, "r": run_id, "ps": bl.ref_start, "pe": bl.ref_end,
                       "env": rel(uris["seasonal_envelope"]), "ref": rel(uris["reference_state"]), "wkb": wkb,
                       "st": json.dumps(dict(astats.get(a.info.asset_code, {}), monitor_start=bl.monitor_start.isoformat())),
                       "ek": cfg.engine_key})
    if params and run_id:
        c.execute(q, params)


def _write_observations(geo, cache, cfg, opt, start, end) -> int:
    n = 0
    r2 = OB.date_rows(cache.s2_dates, start, end)
    r1 = OB.date_rows(cache.s1_dates, start, end)
    for i in range(0, len(r2), 50):           # chunks of dates → bounded transaction size
        rows = OB.s2_rows(geo, cache, cfg.mode, cfg.collection("s2"), r2[i:i + 50])
        with _tx(opt) as c:
            n += OB.write_observations(c, rows, opt.run_id)
    for i in range(0, len(r1), 50):
        rows = OB.s1_rows(geo, cache, cfg.collection("s1"), r1[i:i + 50])
        with _tx(opt) as c:
            n += OB.write_observations(c, rows, opt.run_id)
    return n


# ------------------------------------------------------------------ replay
def _tracker_dir(cell_id: str, cfg: ChangeConfig, data_dir) -> Path:
    return baseline_dir(cell_id, cfg.engine_key, data_dir) / "tracker"


def _bl_hash(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _needs_refresh(cache: CellCache, geo: CellGeometry, cell_id: str, cfg: ChangeConfig, data_dir) -> bool:
    if not cache.meta or cache.meta.get("key", {}).get("aoi") != geo.aoi_hash():
        return True
    on_disk = [d.isoformat() for d, _ in list_dates(ard_dir(cell_id, "s2", data_dir))]
    on_disk1 = [d.isoformat() for d, _ in list_dates(ard_dir(cell_id, "s1", data_dir))]
    return on_disk != cache.meta.get("s2_dates") or on_disk1 != cache.meta.get("s1_dates")


def replay_cell(cell_id: str, from_m: date, to_m: date, opt: Options) -> dict:
    t0 = time.time()
    cfg = load_config(opt.config_path, opt.mode, opt.overrides)
    cell = get_cell(cell_id)
    geo = prepare(cell, cfg, opt)
    bdir = baseline_dir(cell_id, cfg.engine_key, opt.data_dir)
    cache = CellCache(cache_dir(cell_id, opt.data_dir))
    refreshed = False
    if _needs_refresh(cache, geo, cell_id, cfg, opt.data_dir) or not (bdir / "baseline.npz").exists() \
            or not cache.has(f"s2_state_{cfg.mode}"):
        log.info("%s: cache/baseline missing or stale → running baseline step", cell_id)
        baseline_cell(cell_id, opt)
        cache = CellCache(cache_dir(cell_id, opt.data_dir))
        refreshed = True
    bl = Baseline.load(bdir / "baseline.npz")
    blh = _bl_hash(bdir / "baseline.npz")
    first = month_of(bl.monitor_start)
    from_m = max(month_of(from_m), first)
    months = month_range(from_m, to_m)
    det = Detector(geo, cache, bl, cfg, settings().min_valid_fraction)
    tdir = _tracker_dir(cell_id, cfg, opt.data_dir)
    tdir.mkdir(parents=True, exist_ok=True)
    tracks: list[Track] = []
    prev = month_range(first, from_m)[:-1]
    resumed = False
    if prev:
        snap = tdir / f"{prev[-1]:%Y-%m}.pkl"
        if snap.exists():
            d = pickle.loads(snap.read_bytes())
            if d["baseline_hash"] == blh and d["aoi"] == geo.aoi_hash():
                tracks, resumed = d["tracks"], True
                det._next_tid = d["next_tid"]
                det._refilled = d.get("refilled", {})
        if not resumed:
            log.info("%s: no valid snapshot for %s – silently replaying %s..%s", cell_id, prev[-1], prev[0], prev[-1])
            det.run(prev, tracks, on_month=lambda r, tr: _snapshot(tdir, r.month, tr, det, blh, geo))
    stats = {"cell": cell_id, "engine_key": cfg.engine_key, "mode": cfg.mode, "months": len(months),
             "from": from_m.isoformat(), "to": month_of(to_m).isoformat(), "resumed_from_snapshot": resumed,
             "baseline_refreshed": refreshed, "monitor_start": bl.monitor_start.isoformat(), "by_month": {},
             "alerts_new": 0, "alerts_updated": 0, "deferred_by_budget": 0, "provisional": 0, "relinked_existing": 0}
    if opt.use_db and months:
        with _tx(opt) as c:
            stats["cleanup"] = cleanup_for_rerun(c, cell_id, cfg.engine_key, from_m, {t.key for t in tracks},
                                                 opt.publish)

    def on_month(res: MonthResult, tr: list[Track]):
        ms = dict(res.stats)
        if opt.use_db:
            with _tx(opt) as c:
                if opt.publish:
                    ast = write_alerts(c, geo, tr, res.touched, res.month, cfg, opt.run_id)
                    write_asset_months(c, geo, res.asset_months, cfg.engine_key, opt.run_id)
                else:   # shadow run: same planning (marks would-be ALERTED), no alert rows
                    ast = plan_alerts(tr, res.touched, res.month, cfg, cell_id)[1]
                    upsert_candidates(c, geo, tr, res.touched, res.month, cfg.engine_key, opt.run_id)
        else:
            ast = plan_alerts(tr, res.touched, res.month, cfg, cell_id)[1]
        ms.update(ast)
        ms["status_counts"] = _count([a.status for a in res.asset_months])
        for k in ("alerts_new", "alerts_updated", "deferred_by_budget", "provisional", "relinked_existing"):
            stats[k] += ms.get(k, 0)
        stats["by_month"][f"{res.month:%Y-%m}"] = ms
        _snapshot(tdir, res.month, tr, det, blh, geo)

    t1 = time.time()
    det.run(months, tracks, on_month=on_month)
    t2 = time.time()
    nobs = 0
    if opt.use_db and opt.publish and months and not refreshed:
        nobs = _write_observations(geo, cache, cfg, opt, months[0], next_month(months[-1]) - timedelta(days=1))
    stats["observation_rows"] = nobs
    stats["tracks"] = _count([t.state for t in tracks])
    stats["tracks_by_type"] = _count([t.change_type for t in tracks])
    stats["alerted_by_type"] = _count([t.change_type for t in tracks if t.alert_code])
    stats["timing_s"] = {"setup": round(t1 - t0, 1), "detect_and_write": round(t2 - t1, 1),
                         "observations": round(time.time() - t2, 1)}
    (bdir / f"replay_{from_m:%Y-%m}_{month_of(to_m):%Y-%m}.json").write_text(json.dumps(stats, indent=1, default=str))
    return stats


def _count(xs) -> dict:
    out: dict = {}
    for x in xs:
        out[str(x)] = out.get(str(x), 0) + 1
    return out


def _snapshot(tdir: Path, month: date, tracks, det: Detector, blh: str, geo: CellGeometry):
    d = {"tracks": tracks, "next_tid": det._next_tid, "baseline_hash": blh, "aoi": geo.aoi_hash(),
         "refilled": det._refilled}
    tmp = tdir / f"{month:%Y-%m}.pkl.tmp"
    tmp.write_bytes(pickle.dumps(d, protocol=pickle.HIGHEST_PROTOCOL))
    tmp.replace(tdir / f"{month:%Y-%m}.pkl")
