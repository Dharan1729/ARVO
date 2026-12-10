"""Evidence package per alert (docs/03 §10, docs/05 §5.6 Q10): imagery officials can read, not heatmaps.

For each alert:
* **after** = the supporting S2 observation with the highest valid fraction over the asset (ties → latest);
* **before** = a *reference-period* S2 observation in the same season (calendar month within ±`before_month_window`
  of "after"), highest valid fraction (ties → closest day-of-year) — same-season pairs avoid "seasonal change";
* chips cropped to the asset bbox + `margin_m`: true colour (B04/B03/B02, 2–98 % stretch shared by both dates),
  SWIR false colour (B12/B8A/B04), land-state classes (colours from classes.yaml), each with governing boundary
  (yellow), buffer (cyan dashed) and the change polygon (magenta) overlaid;
* a water-area time series (S2 + S1 observations, reference seasonal envelope, months without any usable
  observation shaded, first-seen marker).
Files: ``data/evidence/{alert_code}/*.png``; rows in `evidence_item` with sha256 (re-generation replaces them).
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, timedelta
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import rasterio  # noqa: E402
import shapely  # noqa: E402
from matplotlib.colors import ListedColormap  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from rasterio.windows import Window  # noqa: E402

from llw.change.baseline import Baseline  # noqa: E402
from llw.change.config import ChangeConfig  # noqa: E402
from llw.change.io import AssetRaster, CellCache, CellGeometry, ard_dir, month_of, month_range  # noqa: E402
from llw.config import settings  # noqa: E402
from llw.ml import classes as C  # noqa: E402

log = logging.getLogger("llw.change.evidence")
_TAX = C.load_taxonomy()
KINDS = ("CHIP_BEFORE", "CHIP_AFTER", "SWIR_BEFORE", "SWIR_AFTER", "CLASS_BEFORE", "CLASS_AFTER", "TIMESERIES")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def asset_valid_fraction(cache: CellCache, mode: str, rows: list[int], pos: np.ndarray) -> np.ndarray:
    st = cache.state(mode)
    return np.array([float((np.asarray(st[t])[pos] != C.IGNORE).mean()) if pos.size else 0.0 for t in rows])


def pick_pair(cache: CellCache, mode: str, ar: AssetRaster, support: list[date], bl: Baseline, window: int,
              upto: date | None = None) -> tuple[date | None, date | None, dict]:
    """upto: prefer supporting dates up to this date (the end of the alert's month) so the "after" chip shows
    what the alert was raised on; later dates are used only if none qualify."""
    s2d = cache.s2_dates
    idx = {d: t for t, d in enumerate(s2d)}
    sup = [d for d in support if d in idx]
    if upto is not None and any(d <= upto for d in sup):
        sup = [d for d in sup if d <= upto]
    meta: dict = {}
    after = None
    if sup:
        vf = asset_valid_fraction(cache, mode, [idx[d] for d in sup], ar.aoi_pos)
        k = max(range(len(sup)), key=lambda i: (round(vf[i], 2), sup[i]))
        after = sup[k]
        meta["after_valid_fraction"] = round(float(vf[k]), 3)
    if after is None:
        return None, None, meta
    months = {((after.month - 1 + o) % 12) + 1 for o in range(-window, window + 1)}
    cands = [d for d in s2d if bl.ref_start <= d <= bl.ref_end and d.month in months]
    before = None
    if cands:
        vf = asset_valid_fraction(cache, mode, [idx[d] for d in cands], ar.aoi_pos)
        doy = after.timetuple().tm_yday
        k = max(range(len(cands)), key=lambda i: (round(vf[i], 2),
                                                  -min(abs(cands[i].timetuple().tm_yday - doy),
                                                       365 - abs(cands[i].timetuple().tm_yday - doy))))
        before = cands[k]
        meta["before_valid_fraction"] = round(float(vf[k]), 3)
    return before, after, meta


def _crop_window(geo: CellGeometry, ar: AssetRaster, margin_m: float) -> tuple[int, int, int, int]:
    g = ar.info.buffer if ar.info.buffer is not None else ar.info.governing
    minx, miny, maxx, maxy = g.buffer(margin_m).bounds
    inv = ~geo.cell.transform
    c0, r0 = inv @ (minx, maxy)
    c1, r1 = inv @ (maxx, miny)
    r0, c0 = max(0, int(r0)), max(0, int(c0))
    r1, c1 = min(geo.cell.height, int(np.ceil(r1))), min(geo.cell.width, int(np.ceil(c1)))
    return r0, r1, c0, c1


def _read_bands(path: Path, names: list[str], win) -> tuple[np.ndarray, dict]:
    r0, r1, c0, c1 = win
    with rasterio.open(path) as src:
        desc = [d.upper() if d else None for d in (src.descriptions or [])]
        order = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL"]
        idx = [desc.index(n) + 1 if n in desc else order.index(n) + 1 for n in names]
        a = src.read(idx, window=Window(c0, r0, c1 - c0, r1 - r0)).astype(np.float32)
        tags = src.tags()
    a[a == 0] = np.nan
    return a, tags


def _stretch(a: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    out = (a - lo[:, None, None]) / np.maximum(hi - lo, 1e-6)[:, None, None]
    out = np.clip(np.nan_to_num(out, nan=0.0), 0, 1)
    return np.moveaxis(out, 0, -1)


def _overlay(ax, geo: CellGeometry, win, ar: AssetRaster, change_geom):
    r0, _, c0, _ = win
    inv = ~geo.cell.transform

    def draw(g, **kw):
        if g is None or g.is_empty:
            return
        for poly in shapely.get_parts(g):
            if poly.geom_type != "Polygon":
                continue
            for ring in [poly.exterior, *poly.interiors]:
                xy = np.array([inv @ (x, y) for x, y in ring.coords])
                ax.plot(xy[:, 0] - c0 - 0.5, xy[:, 1] - r0 - 0.5, **kw)
    draw(ar.info.buffer, color="#00e5ff", lw=1.2, ls="--")
    draw(ar.info.governing, color="#ffd400", lw=1.6)
    draw(change_geom, color="#ff00c8", lw=1.8)


def _save(fig, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=100, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def render_alert(alert: dict, geo: CellGeometry, cache: CellCache, bl: Baseline, cfg: ChangeConfig,
                 asset_stats: dict | None, month_status: dict[date, str] | None, data_dir: Path | None = None
                 ) -> list[dict]:
    """alert: {alert_code, asset_code, geom_cell (shapely, cell CRS), supporting_obs [date], first_seen,
    monitoring_month, last_seen}. Returns evidence item dicts (kind, path, sha256, obs_date, collection, meta)."""
    ev = cfg["evidence"]
    data_dir = data_dir or settings().data_dir
    out_dir = data_dir / "evidence" / alert["alert_code"]
    ar = geo.by_code(alert["asset_code"])
    mm = alert.get("monitoring_month")
    upto = (date(mm.year + (mm.month == 12), mm.month % 12 + 1, 1) - timedelta(days=1)) if mm else None
    before, after, meta = pick_pair(cache, cfg.mode, ar, alert["supporting_obs"], bl, int(ev["before_month_window"]),
                                    upto)
    win = _crop_window(geo, ar, float(ev["margin_m"]))
    items: list[dict] = []
    coll = cfg.collection("s2")
    paths = {d: ard_dir(geo.cell.cell_id, "s2", data_dir) / f"{d.isoformat()}.tif" for d in (before, after) if d}
    imgs, tags = {}, {}
    for d, p in paths.items():
        if p.exists():
            imgs[d], tags[d] = _read_bands(p, ["B04", "B03", "B02", "B12", "B8A"], win)
    title = f"{alert['alert_code']} · {alert['asset_code']}"
    for which, d in (("BEFORE", before), ("AFTER", after)):
        if d is None or d not in imgs:
            continue
        a = imgs[d]
        for kind, bands, label in ((f"CHIP_{which}", [0, 1, 2], "true colour B04/B03/B02"),
                                   (f"SWIR_{which}", [3, 4, 0], "SWIR false colour B12/B8A/B04")):
            both = np.concatenate([imgs[x][bands].reshape(3, -1) for x in imgs], axis=1)
            lo = np.nanpercentile(both, 2, axis=1)
            hi = np.nanpercentile(both, 98, axis=1)
            fig, ax = plt.subplots(figsize=(5, 5))
            ax.imshow(_stretch(a[bands], lo, hi), interpolation="nearest")
            _overlay(ax, geo, win, ar, alert["geom_cell"])
            ax.set_title(f"{title}\n{which.lower()} {d} · {label}", fontsize=8)
            ax.set_axis_off()
            p = out_dir / f"{kind.lower()}_{d}.png"
            _save(fig, p)
            items.append({"kind": kind, "path": p, "obs_date": d, "collection": coll,
                          "meta": {"stretch_2_98": [lo.tolist(), hi.tolist()], "acquisition_ids":
                                   tags[d].get("acquisition_ids"), **meta}})
        # land-state chip from the engine's own per-date state (what the engine "saw")
        t = cache.s2_dates.index(d)
        st2 = geo.to_2d(np.asarray(cache.state(cfg.mode)[t]))[win[0]:win[1], win[2]:win[3]]
        colors = ["#ffffff"] + [c.color for c in _TAX.classes]
        fig, ax = plt.subplots(figsize=(5, 5))
        ax.imshow(st2, cmap=ListedColormap(colors), vmin=0, vmax=len(colors) - 1, interpolation="nearest")
        _overlay(ax, geo, win, ar, alert["geom_cell"])
        ax.legend(handles=[Patch(color=c.color, label=c.code) for c in _TAX.classes], fontsize=6, loc="lower right",
                  ncol=3, framealpha=0.8)
        ax.set_title(f"{title}\n{which.lower()} {d} · land state ({cfg.mode}); white = masked / outside AOI", fontsize=8)
        ax.set_axis_off()
        p = out_dir / f"class_{which.lower()}_{d}.png"
        _save(fig, p)
        items.append({"kind": f"CLASS_{which}", "path": p, "obs_date": d, "collection": coll, "meta": {"mode": cfg.mode}})
    p = render_timeseries(alert, geo, cache, bl, cfg, ar, asset_stats, month_status, out_dir)
    if p:
        items.append({"kind": "TIMESERIES", "path": p, "obs_date": None, "collection": None,
                      "meta": {"months": int(ev["timeseries_months"])}})
    for it in items:
        it["sha256"] = _sha(it["path"])
    return items


def render_timeseries(alert, geo, cache, bl, cfg, ar: AssetRaster, asset_stats, month_status, out_dir: Path):
    from llw.change import landstate as LS
    g = ar.gov_pos
    if g.size == 0:
        return None
    end_m = month_of(alert.get("last_seen") or alert["monitoring_month"])
    start_m = month_of(date(end_m.year - int(cfg["evidence"]["timeseries_months"]) // 12, end_m.month, 1))
    st = cache.state(cfg.mode)
    xs2, ys2 = [], []
    for t, d in enumerate(cache.s2_dates):
        if not (start_m <= d <= end_m + timedelta(days=31)):
            continue
        s = np.asarray(st[t])[g]
        v = s != C.IGNORE
        if v.mean() >= 0.5:
            xs2.append(d)
            ys2.append(float(((s == C.W) | (s == C.WV)).sum() / v.sum()) * g.size * 100.0 / 1e4)
    xs1, ys1 = [], []
    if cache.has("s1_code"):
        code = cache.arr("s1_code")
        for t, d in enumerate(cache.s1_dates):
            if not (start_m <= d <= end_m + timedelta(days=31)):
                continue
            c = np.asarray(code[t])[g]
            v = c != LS.S1_INVALID
            if v.mean() >= 0.5:
                xs1.append(d)
                ys1.append(float((c == LS.S1_WATER).sum() / v.sum()) * g.size * 100.0 / 1e4)
    fig, ax = plt.subplots(figsize=(9, 3.2))
    months = month_range(start_m, end_m)
    if asset_stats and asset_stats.get("wet_fraction_envelope_by_month"):
        env = {e["month"]: e for e in asset_stats["wet_fraction_envelope_by_month"]}
        xe, lo, hi = [], [], []
        for m in months:
            e = env.get(m.month)
            if e and e["min"] is not None:
                xe.append(m + timedelta(days=14))
                lo.append(e["min"] * g.size * 100 / 1e4)
                hi.append(e["max"] * g.size * 100 / 1e4)
        if xe:
            ax.fill_between(xe, lo, hi, color="#1f78b4", alpha=0.12, step="mid",
                            label=f"reference envelope {bl.ref_start.year}–{bl.ref_end.year} (S2)")
    for m in months:
        s = (month_status or {}).get(m)
        if s == "NO_OBSERVATION":
            ax.axvspan(m, m + timedelta(days=30), color="#999999", alpha=0.25, lw=0)
        elif s == "S1_ONLY":
            ax.axvspan(m, m + timedelta(days=30), color="#a6cee3", alpha=0.25, lw=0)
    ax.plot(xs2, ys2, "o-", ms=3, lw=1, color="#1f78b4", label="S2 water+aquatic veg (≥50 % valid)")
    if xs1:
        ax.plot(xs1, ys1, "s", ms=3, color="#6a3d9a", alpha=0.7, label="S1 water (VV Otsu)")
    if alert.get("first_seen"):
        ax.axvline(alert["first_seen"], color="#ff00c8", lw=1.2, label=f"change first seen {alert['first_seen']}")
    ax.set_ylim(bottom=0)
    ax.set_ylabel("ha within governing boundary")
    ax.set_title(f"{alert['alert_code']} · {alert['asset_code']} · grey = no usable observation, "
                 "light blue = S1 only", fontsize=8)
    ax.legend(fontsize=6, loc="upper left")
    ax.grid(alpha=0.3)
    p = out_dir / "timeseries.png"
    _save(fig, p)
    return p


# ------------------------------------------------------------------ DB driver
def evidence_cell(cell_id: str, cfg: ChangeConfig, geo: CellGeometry, cache: CellCache, bl: Baseline,
                  force: bool, run_id: str | None, data_dir: Path | None = None) -> dict:
    from sqlalchemy import text

    from llw.change.baseline import baseline_dir
    from llw.change.io import reproject
    from llw.db import tx
    data_dir = data_dir or settings().data_dir
    with tx() as c:
        rows = c.execute(text("""
            SELECT al.alert_id, al.alert_code, a.asset_code, ST_AsBinary(al.geom) AS wkb, al.first_seen, al.last_seen,
                   al.monitoring_month,
                   (SELECT array_agg(DISTINCT d ORDER BY d) FROM alert_candidate ac
                      JOIN change_candidate cc ON cc.candidate_id = ac.candidate_id, unnest(cc.supporting_obs) d
                     WHERE ac.alert_id = al.alert_id) AS sup,
                   EXISTS (SELECT 1 FROM evidence_item e WHERE e.alert_id = al.alert_id) AS has_ev
            FROM alert al JOIN asset a ON a.asset_id = al.asset_id WHERE al.cell_id = :c ORDER BY al.alert_code"""),
            {"c": cell_id}).all()
        ms = c.execute(text("""SELECT a.asset_code, s.month, s.status FROM asset_month_status s
                               JOIN asset a ON a.asset_id = s.asset_id WHERE a.cell_id = :c"""), {"c": cell_id}).all()
    status: dict[str, dict[date, str]] = {}
    for r in ms:
        status.setdefault(r.asset_code, {})[r.month] = r.status
    bdir = baseline_dir(cell_id, cfg.engine_key, data_dir)
    n_alerts = n_items = skipped = 0
    for r in rows:
        if r.has_ev and not force:
            skipped += 1
            continue
        try:
            geo.by_code(r.asset_code)
        except KeyError:
            skipped += 1
            continue
        g = reproject(shapely.from_wkb(bytes(r.wkb)), "EPSG:4326", geo.cell.crs)
        sp = bdir / "assets" / f"{r.asset_code}.json"
        alert = {"alert_code": r.alert_code, "asset_code": r.asset_code, "geom_cell": g,
                 "supporting_obs": list(r.sup or []), "first_seen": r.first_seen, "last_seen": r.last_seen,
                 "monitoring_month": r.monitoring_month}
        items = render_alert(alert, geo, cache, bl, cfg, json.loads(sp.read_text()) if sp.exists() else None,
                             status.get(r.asset_code), data_dir)
        with tx(actor="llw.change") as c:
            c.execute(text("DELETE FROM evidence_item WHERE alert_id = :a AND kind = ANY(:k)"),
                      {"a": r.alert_id, "k": list(KINDS)})
            for it in items:
                rel = str(Path(it["path"]).resolve().relative_to(data_dir.resolve()))
                c.execute(text("""INSERT INTO evidence_item (alert_id, kind, uri, sha256, obs_date, collection, meta)
                                  VALUES (:a, :k, :u, :s, :d, :c, CAST(:m AS jsonb))"""),
                          {"a": r.alert_id, "k": it["kind"], "u": rel, "s": it["sha256"], "d": it["obs_date"],
                           "c": it["collection"], "m": json.dumps(dict(it["meta"], engine_key=cfg.engine_key,
                                                                       run_id=run_id), default=str)})
        n_alerts += 1
        n_items += len(items)
    return {"cell": cell_id, "alerts_with_new_evidence": n_alerts, "evidence_items": n_items, "skipped": skipped}
