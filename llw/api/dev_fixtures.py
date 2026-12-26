"""SYNTHETIC development fixtures for the API/dashboard — never real data.

Everything created here is clearly marked: asset codes ``DEMO-nnnn``, alert codes ``DEMO-ALT-nnnn``, processing
cell ``DEMO1``, data source ``DEMO_SYNTHETIC``, districts ``DEMO North`` / ``DEMO South``, pipeline runs with
``code_version = 'demo-synthetic'``. Synthetic rasters go to ``data/ard/DEMO1``, ``data/products/DEMO1`` and chips
to ``data/evidence/DEMO-ALT-*``.

By default fixtures are loaded into a **separate database** (``llw_demo`` on the same server), created on demand
with all migrations applied, so they can never mix with real registry/alert data:

    .venv/bin/python -m llw.api.dev_fixtures                 # create llw_demo + load + seed demo users
    LLW_DB_URL=postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw_demo .venv/bin/uvicorn llw.api.main:app
    .venv/bin/python -m llw.api.dev_fixtures --purge         # remove DEMO rows + files (or --drop-db)

``--in-place`` loads into the configured database instead, but only if it holds no non-DEMO assets.
Note: ``audit_event`` is append-only by design, so audit rows written for DEMO alerts survive a purge
(use the separate database, or ``--drop-db``, for a clean slate).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import shutil
from pathlib import Path

import numpy as np
from sqlalchemy import text
from sqlalchemy.engine import make_url

from llw.config import REPO_ROOT, settings

log = logging.getLogger("llw.api.dev_fixtures")

CELL = "DEMO1"
CODE_VERSION = "demo-synthetic"
SOURCE = "DEMO_SYNTHETIC"
DISTRICTS = {"N": ("DEMO-DN", "DEMO North"), "S": ("DEMO-DS", "DEMO South")}
BBOX = (78.300, 17.500, 78.320, 17.520)          # ~2.1 x 2.2 km synthetic cell
TODAY = dt.date.today()
MONITOR_MONTH = (TODAY.replace(day=1) - dt.timedelta(days=1)).replace(day=1)   # last full month

# Spectral signatures ×10000: B02,B03,B04,B05,B06,B07,B08,B8A,B11,B12
SIG = {
    "W": [600, 700, 500, 450, 400, 350, 300, 280, 150, 100],
    "V": [400, 700, 400, 1200, 2800, 3300, 3500, 3600, 2000, 1000],
    "S": [1200, 1500, 1800, 2100, 2300, 2400, 2500, 2600, 3000, 2500],
    "F": [1700, 1900, 2200, 2400, 2500, 2600, 2700, 2750, 3600, 3200],
    "I": [1500, 1550, 1650, 1750, 1850, 1950, 2000, 2050, 2300, 2100],
}
SCL = {"W": 6, "V": 4, "S": 5, "F": 5, "I": 5}
CLASS_ID = {"W": 1, "WV": 2, "V": 3, "S": 4, "F": 5, "I": 6}

# code, name, kind, district key, mandal, centre offset (m from cell SW), semi-axes (m), governing type, buffer m
ASSETS = [
    ("DEMO-0001", "Demo Pedda Cheruvu (synthetic)", "LAKE", "N", "Demo Mandal A", (600, 1500), (260, 170), "FTL_FINAL", 30),
    ("DEMO-0002", "Demo Chinna Kunta (synthetic)", "KUNTA", "N", "Demo Mandal A", (1500, 1700), (90, 70), "MAPPED", 9),
    ("DEMO-0003", "Demo Nalla Cheruvu (synthetic)", "TANK", "S", "Demo Mandal B", (700, 600), (200, 140), "MAPPED", 30),
    ("DEMO-0004", "Demo Ranga Kunta (synthetic)", "KUNTA", "S", "Demo Mandal B", (1550, 650), (120, 90), "MAPPED", 9),
    ("DEMO-0005", "Demo Bandam Kunta (synthetic)", "TANK", "N", "Demo Mandal C", (1650, 1150), (110, 80), "MAPPED", 9),
    ("DEMO-0006", "Demo Eri Pond (synthetic)", "POND", "S", "Demo Mandal B", (300, 250), (60, 45), "MAPPED", 9),
]
ARD_DATES = ["2025-11-10", "2026-02-14", "2026-04-20", "2026-06-18", "2026-08-22", "2026-09-26", "2026-10-03",
             "2026-10-21"]
CLOUDY = {"2026-08-22": 0.45, "2026-06-18": 0.15}      # fraction of cell covered by synthetic cloud


# ======================================================================== database plumbing
def demo_db_url(base_url: str | None = None, name: str = "llw_demo") -> str:
    u = make_url(base_url or settings().db_url)
    return u.set(database=name).render_as_string(hide_password=False)


def _pg_dsn(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def ensure_database(url: str) -> bool:
    """Create the database (if missing) and apply every migration in db/migrations. Returns True if created."""
    import psycopg
    u = make_url(url)
    admin = _pg_dsn(u.set(database="postgres").render_as_string(hide_password=False))
    created = False
    with psycopg.connect(admin, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (u.database,)).fetchone():
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", u.database):
                raise ValueError(f"unsafe database name {u.database!r}")
            c.execute(f'CREATE DATABASE "{u.database}"')
            created = True
    with psycopg.connect(_pg_dsn(url), autocommit=True) as c:
        for f in sorted((REPO_ROOT / "db" / "migrations").glob("*.sql")):
            c.execute(f.read_text())
    return created


def use_database(url: str) -> None:
    """Point llw.config / llw.db at ``url`` for this process."""
    from llw import db as llw_db
    from llw import config as llw_config
    os.environ["LLW_DB_URL"] = url
    llw_config.settings.cache_clear()
    llw_db.engine.cache_clear()


def _has_real_assets(c) -> int:
    return c.execute(text("SELECT count(*) FROM asset WHERE asset_code NOT LIKE 'DEMO-%'")).scalar()


# ======================================================================== geometry
def _cell():
    from llw.grid import snap_cell
    return snap_cell(CELL, "demo_synthetic", "synthetic", BBOX)


def _geoms(cell):
    """Shapely geometries in the cell CRS for assets and synthetic change patches."""
    from shapely import affinity
    from shapely.geometry import Point, box
    x0, y0 = cell.bounds[0], cell.bounds[1]
    out = {}
    for code, _n, _k, _d, _m, (cx, cy), (ax, ay), _g, buf in ASSETS:
        lake = affinity.scale(Point(x0 + cx, y0 + cy).buffer(1, 64), ax, ay)
        mapped = affinity.scale(lake, 0.93, 0.95)
        out[code] = {"lake": lake, "mapped": mapped, "buffer": lake.buffer(buf).difference(lake), "buffer_m": buf,
                     "centre": (x0 + cx, y0 + cy), "axes": (ax, ay)}
    c1 = out["DEMO-0001"]
    cx, cy = c1["centre"]
    out["F1"] = c1["lake"].intersection(box(cx + 120, cy + 20, cx + 300, cy + 200))          # earth fill NE lobe
    out["F1_small"] = c1["lake"].intersection(box(cx + 170, cy + 60, cx + 300, cy + 200))
    c3 = out["DEMO-0003"]
    cx, cy = c3["centre"]
    out["B3"] = out["DEMO-0003"]["lake"].buffer(30).difference(out["DEMO-0003"]["lake"]).intersection(
        box(cx - 260, cy - 60, cx - 150, cy + 60))                                             # built in buffer
    c4 = out["DEMO-0004"]
    cx, cy = c4["centre"]
    out["B4"] = c4["lake"].intersection(box(cx - 130, cy - 100, cx - 50, cy - 10))             # built inside
    c2 = out["DEMO-0002"]
    cx, cy = c2["centre"]
    out["W2"] = c2["lake"].intersection(box(cx + 20, cy - 80, cx + 100, cy + 80))               # water loss strip
    return out


def _to_wgs84(geom, crs):
    import shapely
    from pyproj import Transformer
    tf = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    return shapely.transform(geom, lambda xy: np.column_stack(tf.transform(xy[:, 0], xy[:, 1])))


def _mp_wkt(g) -> str:
    from shapely.geometry import MultiPolygon
    if g.geom_type == "Polygon":
        g = MultiPolygon([g])
    return g.wkt


# ======================================================================== synthetic scene model
def _season(d: dt.date) -> float:
    """Fraction of lake area holding water: full after monsoon (Sep–Nov), lowest in May."""
    return 0.80 + 0.17 * math.cos(2 * math.pi * (d.timetuple().tm_yday - 290) / 365)


def _active(d: dt.date) -> dict[str, str]:
    """Which change patches are present on date d → class code."""
    on = {}
    if d >= dt.date(2026, 6, 10):
        on["F1_small"] = "F"
    if d >= dt.date(2026, 8, 15):
        on["F1"] = "F"
    if d >= dt.date(2026, 8, 1):
        on["B3"] = "I"
    if d >= dt.date(2026, 7, 1):
        on["B4"] = "I"
    if d >= dt.date(2026, 9, 15):
        on["W2"] = "S"
    return on


def _write_rasters(cell, geoms, data_dir: Path) -> list[dict]:
    import rasterio
    from rasterio.features import rasterize
    from shapely import affinity
    rng = np.random.default_rng(42)
    H, W = cell.height, cell.width
    # blocky 200 m 'fields' of vegetation / bare soil
    blocks = rng.random((H // 20 + 1, W // 20 + 1)) < 0.6
    base = np.where(np.kron(blocks, np.ones((20, 20), bool))[:H, :W], "V", "S")
    out = []
    for ds in ARD_DATES:
        d = dt.date.fromisoformat(ds)
        cls = base.copy()
        for code, *_ in ASSETS:
            g = geoms[code]
            frac = _season(d)
            water = affinity.scale(g["lake"], math.sqrt(frac), math.sqrt(frac))
            rim = rasterize([(g["lake"], 1)], (H, W), transform=cell.transform, fill=0).astype(bool)
            wm = rasterize([(water, 1)], (H, W), transform=cell.transform, fill=0).astype(bool)
            cls[rim] = "S"
            cls[wm] = "W"
        for key, c in _active(d).items():
            m = rasterize([(geoms[key], 1)], (H, W), transform=cell.transform, fill=0).astype(bool)
            cls[m] = c
        refl = np.zeros((10, H, W), np.float32)
        scl = np.zeros((H, W), np.uint8)
        for c, sig in SIG.items():
            m = cls == c
            refl[:, m] = np.array(sig, np.float32)[:, None]
            scl[m] = SCL[c]
        refl *= rng.normal(1.0, 0.06, (1, H, W)).astype(np.float32)
        refl += rng.normal(0, 40, (10, H, W)).astype(np.float32)
        landstate = np.vectorize(lambda c: CLASS_ID[c])(cls).astype(np.uint8)
        cf = CLOUDY.get(ds, 0.0)
        if cf:
            yy, xx = np.mgrid[0:H, 0:W]
            cloud = (xx + 0.4 * yy) < cf * (W + 0.4 * H)
            refl[:, cloud] = 7000
            scl[cloud] = 9
            landstate[cloud] = 0
        bands = np.clip(refl, 1, 65535).astype(np.uint16)
        ard = data_dir / "ard" / CELL / "s2" / f"{ds}.tif"
        prod = data_dir / "products" / CELL / "s2" / f"{ds}_landstate.tif"
        ard.parent.mkdir(parents=True, exist_ok=True)
        prod.parent.mkdir(parents=True, exist_ok=True)
        prof = dict(driver="GTiff", width=W, height=H, crs=cell.crs, transform=cell.transform, tiled=True,
                    blockxsize=256, blockysize=256, compress="deflate")
        with rasterio.open(ard, "w", count=11, dtype="uint16", nodata=0, **prof) as dst:
            dst.write(bands, indexes=list(range(1, 11)))
            dst.write(scl, 11)
            dst.descriptions = ("B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL")
            dst.update_tags(acquisition_ids=f"SYNTHETIC_{ds}", processing_baseline="synthetic", synthetic="true")
        with rasterio.open(prod, "w", count=1, dtype="uint8", nodata=0, **prof) as dst:
            dst.write(landstate, 1)
        out.append({"date": ds, "ard": ard, "prod": prod, "valid": 1.0 - cf})
    return out


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ======================================================================== load
def load(data_dir: Path | None = None, in_place_ok: bool = False) -> dict:
    """Load all fixtures into the database currently configured in llw.config (idempotent: purges first)."""
    from llw.api.seed import seed_users
    from llw.db import engine, tx
    data_dir = data_dir or settings().data_dir
    with engine().connect() as c:
        if _has_real_assets(c) and not in_place_ok:
            raise SystemExit("refusing to load DEMO fixtures: database contains real (non-DEMO) assets")
    purge(data_dir, quiet=True)
    cell = _cell()
    geoms = _geoms(cell)
    rasters = _write_rasters(cell, geoms, data_dir)
    stats = {"assets": 0, "alerts": 0, "observations": 0}

    with tx(actor="demo-fixtures") as c:
        q = lambda sql, **p: c.execute(text(sql), p)  # noqa: E731
        q("""INSERT INTO data_source(source_id, publisher, licence_note, authority_level, notes)
             VALUES (:s, 'Synthetic fixture generator (NOT REAL DATA)', 'synthetic', 'DERIVED',
                     'Created by llw.api.dev_fixtures for development/testing only')""", s=SOURCE)
        snap = q("""INSERT INTO source_snapshot(source_id, retrieved_at, method, raw_uri, record_count)
                    VALUES (:s, now(), 'synthetic', 'synthetic://demo', :n) RETURNING snapshot_id""",
                 s=SOURCE, n=len(ASSETS)).scalar()
        for k, (code, name) in DISTRICTS.items():
            q("INSERT INTO admin_unit(code, level, name, parent_code) VALUES (:c, 'DISTRICT', :n, 'TS')", c=code, n=name)
        from shapely.geometry import box as _box
        poly = _to_wgs84(_box(*cell.bounds), cell.crs)
        q("""INSERT INTO processing_cell(cell_id, name, stratum, crs, res_m, transform, width, height, geom)
             VALUES (:c, 'demo_synthetic', 'synthetic', :crs, 10, :t, :w, :h, ST_GeomFromText(:g, 4326))""",
          c=CELL, crs=cell.crs, t=list(cell.transform)[:6], w=cell.width, h=cell.height, g=poly.wkt)
        mv = q("""INSERT INTO model_version(name, task, architecture, classes, artifact_sha256, training_data_snapshot,
                                            metrics, approved_by, approved_at)
                  VALUES ('demo-landstate', 'landstate_seg', 'synthetic (no model)', CAST(:cl AS jsonb), :sha,
                          'synthetic', '{"note":"synthetic"}', 'demo-fixtures', now()) RETURNING model_version_id""",
               cl=json.dumps(CLASS_ID), sha=hashlib.sha256(b"demo-model").hexdigest()).scalar()
        runs = {}
        for kind in ("INGEST_S2", "INFER", "CHANGE"):
            runs[kind] = q("""INSERT INTO pipeline_run(kind, code_version, model_version_id, params, params_sha256,
                                                       finished_at, status, stats)
                              VALUES (:k, :v, :m, CAST(:js AS jsonb), :h, now(), 'OK', CAST(:js AS jsonb))
                              RETURNING run_id""", k=kind, v=CODE_VERSION, m=mv if kind != "INGEST_S2" else None,
                           h=hashlib.sha256(kind.encode()).hexdigest(), js='{"synthetic": true}').scalar()
        for r in rasters:
            q("""INSERT INTO cell_observation(cell_id, obs_date, collection, acquisition_ids, ard_uri, ard_sha256, bands,
                                              valid_fraction, run_id)
                 VALUES (:c, :d, 'sentinel-2-c1-l2a', :aq, :u, :sha, :b, :v, :r)""",
              c=CELL, d=r["date"], aq=[f"SYNTHETIC_{r['date']}"], u=str(r["ard"].relative_to(data_dir)),
              sha=_sha(r["ard"]), b=["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL"],
              v=r["valid"], r=runs["INGEST_S2"])
            q("""INSERT INTO cell_product(cell_id, obs_date, collection, product, uri, model_version_id, run_id)
                 VALUES (:c, :d, 'sentinel-2-c1-l2a', 'landstate', :u, :m, :r)""",
              c=CELL, d=r["date"], u=str(r["prod"].relative_to(data_dir)), m=mv, r=runs["INFER"])
        inst = q("""INSERT INTO legal_instrument(kind, reference, issued_by, issued_on)
                    VALUES ('FTL_NOTIFICATION', 'DEMO/FTL/2024/001 (synthetic)', 'Demo Lake Authority (synthetic)',
                            '2024-03-15') RETURNING instrument_id""").scalar()
        asset_ids: dict[str, str] = {}
        gov_ids: dict[str, int] = {}
        for i, (code, name, kind, dk, mandal, _c, _a, gtype, bufm) in enumerate(ASSETS, 1):
            dcode, dname = DISTRICTS[dk]
            ref = {"WBS_2011": "Existing", "WBS_2023": "Partially encroached" if i in (1, 3) else "Existing",
                   "source": "synthetic"}
            aid = q("""INSERT INTO asset(asset_code, kind, primary_name, name_te, district_code, district_name,
                                         mandal_code, mandal_name, village_name, cell_id, monitoring_state, priority,
                                         reference_status, governing_reason)
                       VALUES (:code, CAST(:k AS asset_kind), :n, :te, :dc, :dn, :mc, :mn, :vn, :cell, :ms, :p,
                               CAST(:ref AS jsonb), :gr) RETURNING asset_id""",
                    code=code, k=kind, n=name, te=f"డెమో {i}", dc=dcode, dn=dname,
                    mc="DEMO-M-" + mandal[-1], mn=mandal, vn=f"Demo Village {i}", cell=CELL,
                    ms="DRAFT" if code == "DEMO-0006" else "MONITORED", p=1 if i <= 2 else 3, ref=json.dumps(ref),
                    gr=("Final notified FTL takes precedence over mapped outline (synthetic)" if gtype == "FTL_FINAL"
                        else "Only mapped outline available (synthetic)")).scalar()
            asset_ids[code] = aid
            g = geoms[code]
            srs = {}
            for tag in ("mapped", "ftl", "buffer"):
                srs[tag] = q("""INSERT INTO source_record(snapshot_id, native_id, attributes, geom, geom_valid, content_sha256)
                                VALUES (:s, :nid, CAST(:a AS jsonb), NULL, true, :h) RETURNING source_record_id""",
                             s=snap, nid=f"{code}/{tag}", a=json.dumps({"synthetic": True, "name": name}),
                             h=hashlib.sha256(f"{code}{tag}".encode()).hexdigest()).scalar()

            def boundary(btype, lstatus, geom, src=None, derived=None, rule=None, instrument=None, acc=None, cap=None):
                return q("""INSERT INTO asset_boundary(asset_id, btype, lstatus, geom, area_m2, source_record_id,
                                derived_from_boundary_id, derivation_rule, instrument_id, positional_accuracy_m,
                                capture_method)
                            VALUES (:a, CAST(:bt AS boundary_type), CAST(:ls AS legal_status),
                                    ST_Multi(ST_GeomFromText(:g, 4326)), ST_Area(ST_GeomFromText(:g, 4326)::geography),
                                    :src, :der, :rule, :inst, :acc, :cap) RETURNING boundary_id""",
                         a=aid, bt=btype, ls=lstatus, g=_mp_wkt(_to_wgs84(geom, cell.crs)), src=src, der=derived,
                         rule=rule, inst=instrument, acc=acc, cap=cap).scalar()
            mapped_id = boundary("MAPPED", "NONE", g["mapped"] if gtype == "FTL_FINAL" else g["lake"], srs["mapped"],
                                 acc=10, cap="synthetic digitisation")
            gov = mapped_id
            if gtype == "FTL_FINAL":
                gov = boundary("FTL_FINAL", "FINAL", g["lake"], srs["ftl"], instrument=inst, acc=4.8,
                               cap="synthetic georeferenced FTL map")
            boundary("BUFFER_DERIVED", "NONE", g["lake"].buffer(bufm), derived=gov,
                     rule=f"{bufm} m from governing boundary ({'≥' if bufm == 30 else '<'}10 ha rule, synthetic)")
            boundary("OBSERVED_MAX_EXTENT", "NONE", g["lake"].buffer(-5), cap="synthetic max observed water extent")
            q("UPDATE asset SET governing_boundary_id = :b WHERE asset_id = :a", b=gov, a=aid)
            gov_ids[code] = gov
            for scheme, val in (("HMDA_LAKE_ID", f"DEMO-HMDA-{100 + i}"), ("TGRAC_L29_FID", f"DEMO-{9000 + i}"),
                                ("SURVEY_NO", f"DEMO-{120 + i}/{i}")):
                q("INSERT INTO asset_identifier(asset_id, scheme, value, source_record_id) VALUES (:a, :s, :v, :r)",
                  a=aid, s=scheme, v=val, r=srs["mapped"])
            q("""INSERT INTO asset_source_link(asset_id, source_record_id, match_method, match_score, iou, decision,
                                               decided_by, decided_at)
                 VALUES (:a, :r, 'self', 1.0, 1.0, 'ACCEPTED', 'demo-fixtures', now()),
                        (:a, :r2, 'iou', 0.82, 0.78, 'PROPOSED', NULL, NULL)""",
              a=aid, r=srs["mapped"], r2=srs["ftl"])
            stats["assets"] += 1

            # ------------- observations: ~2 per month for 24 months, explicit gaps
            lake_area = g["lake"].area
            start = (TODAY.replace(day=1) - dt.timedelta(days=730)).replace(day=1)
            d = start
            while d <= TODAY:
                for day in (9, 24):
                    od = d.replace(day=day)
                    if od > TODAY or (od.year, od.month) == (2025, 7):        # 2025-07: no acquisition at all
                        continue
                    vf = 0.35 if od.month in (7, 8) and od.day == 9 else (0.6 if (od.year, od.month) == (2026, 7) else 0.97)
                    if code == "DEMO-0005" and od.month in (6, 7, 8, 9):
                        vf = 0.4                                                # persistently cloudy asset
                    act = _active(od)
                    lost = sum(geoms[k].intersection(g["lake"]).area for k in act if k in ("F1", "B4", "W2", "F1_small")
                               and geoms[k].intersects(g["lake"]))
                    water = max(0.0, _season(od) * lake_area - lost)
                    wf = water / lake_area
                    fill = sum(geoms[k].intersection(g["lake"]).area for k, c2 in act.items() if c2 == "F") / lake_area
                    built = sum(geoms[k].intersection(g["lake"]).area for k, c2 in act.items() if c2 == "I") / lake_area
                    fr = {"W": round(wf, 4), "WV": 0.02, "V": round(max(0, (1 - wf) * 0.4), 4),
                          "S": round(max(0, (1 - wf) * 0.6 - fill - built), 4), "F": round(fill, 4), "I": round(built, 4)}
                    q("""INSERT INTO observation(asset_id, obs_date, collection, run_id, valid_fraction, water_area_m2,
                                                 class_fractions, indices)
                         VALUES (:a, :d, 'sentinel-2-c1-l2a', :r, :vf, :w, CAST(:cf AS jsonb), CAST(:ix AS jsonb))""",
                      a=aid, d=od, r=runs["CHANGE"], vf=vf, w=round(water, 1), cf=json.dumps(fr),
                      ix=json.dumps({"MNDWI": round(-0.3 + 0.8 * wf, 3), "NDVI": 0.25, "NDBI": round(-0.2 + built, 3)}))
                    stats["observations"] += 1
                d = (d + dt.timedelta(days=32)).replace(day=1)

    # ------------- alerts, evidence, lifecycle history
    alerts = [
        # code, asset, patch, change_type, from, to, zone, sev label, sev, conf, first_seen, month, provisional, n_sup
        ("DEMO-ALT-0001", "DEMO-0001", "F1", "EARTH_FILL", "W", "F", "INSIDE_GOVERNING", "HIGH", 0.91, 0.86,
         "2026-06-18", MONITOR_MONTH, False, 4),
        ("DEMO-ALT-0002", "DEMO-0003", "B3", "NEW_BUILT", "V", "I", "INSIDE_BUFFER", "MEDIUM", 0.64, 0.74,
         "2026-08-22", MONITOR_MONTH, False, 3),
        ("DEMO-ALT-0003", "DEMO-0002", "W2", "WATER_LOSS_PERSISTENT", "W", "S", "INSIDE_GOVERNING", "LOW", 0.35, 0.58,
         "2026-09-26", MONITOR_MONTH, True, 1),
        ("DEMO-ALT-0004", "DEMO-0004", "B4", "NEW_BUILT", "W", "I", "INSIDE_GOVERNING", "HIGH", 0.88, 0.81,
         "2026-08-22", (MONITOR_MONTH - dt.timedelta(days=1)).replace(day=1), False, 4),
        ("DEMO-ALT-0005", "DEMO-0001", "F1_small", "WATER_LOSS_PERSISTENT", "W", "S", "INSIDE_GOVERNING", "LOW", 0.30,
         0.52, "2026-06-18", (MONITOR_MONTH - dt.timedelta(days=62)).replace(day=1), False, 2),
        ("DEMO-ALT-0006", "DEMO-0003", "B3", "NEW_BUILT", "V", "I", "INSIDE_BUFFER", "MEDIUM", 0.60, 0.70,
         "2026-08-22", (MONITOR_MONTH - dt.timedelta(days=1)).replace(day=1), False, 3),
    ]
    from llw.api.chips import render_chip
    with tx(actor="demo-pipeline") as c:
        q = lambda sql, **p: c.execute(text(sql), p)  # noqa: E731
        cell_poly = {}
        for (code, acode, patch, ctype, fc, tc, zone, sl, sev, conf, fs, month, prov, nsup) in alerts:
            aid = asset_ids[acode]
            g = _mp_wkt(_to_wgs84(geoms[patch], cell.crs))
            supp = [x for x in ARD_DATES if x >= fs][:max(nsup, 1)]
            cand = q("""INSERT INTO change_candidate(asset_id, run_id, geom, area_m2, from_class, to_class, zone,
                            zone_areas, first_seen, last_seen, n_obs_supporting, n_obs_contradicting, seasonal_test,
                            confidence, severity, tier, state, supporting_obs)
                        VALUES (:a, :r, ST_Multi(ST_GeomFromText(:g, 4326)), ST_Area(ST_GeomFromText(:g, 4326)::geography),
                                :fc, :tc, CAST(:z AS zone_class), CAST(:za AS jsonb), :fs, :ls, :n, 0, 'OUTSIDE_SEASONAL_RANGE',
                                :conf, :sev, 'A', 'ALERTED', CAST(:supp AS date[]))
                        RETURNING candidate_id""",
                     a=aid, r=runs["CHANGE"], g=g, fc=fc, tc=tc, z=zone,
                     za=json.dumps({"INSIDE_GOVERNING": round(geoms[patch].intersection(geoms[acode]["lake"]).area, 1),
                                    "INSIDE_BUFFER": round(geoms[patch].difference(geoms[acode]["lake"]).area, 1)}),
                     fs=fs, ls=supp[-1] if supp else fs, n=nsup, conf=conf, sev=sev, supp=supp).scalar()
            dk = next(a[3] for a in ASSETS if a[0] == acode)
            alert_id = q("""INSERT INTO alert(alert_code, asset_id, governing_boundary_id, geom, area_m2, change_type, zone,
                                severity_label, severity, confidence, monitoring_month, first_seen, provisional, summary,
                                district_code, mandal_code, run_id, inside_m2)
                            VALUES (:code, :a, :gb, ST_Multi(ST_GeomFromText(:g, 4326)),
                                    ST_Area(ST_GeomFromText(:g, 4326)::geography), :ct, CAST(:z AS zone_class), :sl, :sev,
                                    :conf, :m, :fs, :prov, :sum, :dc, :mc, :r, :ins) RETURNING alert_id""",
                            code=code, a=aid, gb=gov_ids[acode], g=g, ct=ctype, z=zone, sl=sl, sev=sev, conf=conf,
                            m=month, fs=fs, prov=prov, dc=DISTRICTS[dk][0],
                            mc="DEMO-M-" + next(a[4] for a in ASSETS if a[0] == acode)[-1], r=runs["CHANGE"],
                            ins=round(geoms[patch].intersection(geoms[acode]["lake"]).area, 1),
                            sum=f"SYNTHETIC: {ctype.replace('_', ' ').lower()} ({fc}→{tc}) detected {zone.replace('_', ' ').lower()} "
                                f"of {acode}, first seen {fs}, supported by {nsup} observation(s).").scalar()
            q("INSERT INTO alert_candidate(alert_id, candidate_id) VALUES (:a, :c)", a=alert_id, c=cand)
            cell_poly[code] = alert_id
            stats["alerts"] += 1
    # evidence chips (rendered from the synthetic ARD, then frozen as evidence files with SHA-256)
    with tx(actor="demo-pipeline") as c:
        for (code, acode, patch, *_rest) in alerts:
            fs = _rest[7]
            before = max([x for x in ARD_DATES if x < fs and x not in CLOUDY] or [ARD_DATES[0]])
            after = ARD_DATES[-1]
            edir = data_dir / "evidence" / code
            edir.mkdir(parents=True, exist_ok=True)
            for kind, date, product in (("CHIP_BEFORE", before, "rgb"), ("CHIP_AFTER", after, "rgb"),
                                        ("CLASS_BEFORE", before, "landstate"), ("CLASS_AFTER", after, "landstate")):
                png = render_chip(acode, date, product, code)
                p = edir / f"{kind.lower()}_{date}.png"
                p.write_bytes(png)
                c.execute(text("""INSERT INTO evidence_item(alert_id, kind, uri, sha256, obs_date, collection, meta)
                                  VALUES ((SELECT alert_id FROM alert WHERE alert_code = :code), :k, :u, :s, :d,
                                          'sentinel-2-c1-l2a', CAST(:m AS jsonb))"""),
                          {"code": code, "k": kind, "u": str(p.relative_to(data_dir)), "s": hashlib.sha256(png).hexdigest(),
                           "d": date, "m": json.dumps({"product": product, "synthetic": True,
                                                       "acquisition_ids": [f"SYNTHETIC_{date}"], "cloud_pct": 0})})
    # lifecycle history, attributed to demo users (each step goes through the DB audit trigger)
    history = {
        "DEMO-ALT-0002": [("officer", "TRIAGED", None, "Visible new structure west of tank in buffer.")],
        "DEMO-ALT-0004": [("officer", "TRIAGED", None, "Clear built-up inside FTL."),
                          ("officer", "ASSIGNED_FIELD", None, "[assigned to inspector] Please verify on site.")],
        "DEMO-ALT-0005": [("analyst", "TRIAGED", None, None),
                          ("analyst", "DISMISSED", "SEASONAL_WATER", "Within seasonal drawdown; no material change."),
                          ("reviewer", "CLOSED", None, None)],
        "DEMO-ALT-0006": [("officer", "TRIAGED", None, None), ("officer", "ASSIGNED_FIELD", None, None),
                          ("inspector", "FIELD_VERIFIED", None, "Compound wall + shed observed on site.")],
    }
    for code, steps in history.items():
        for actor, to, reason, comment in steps:
            with tx(actor=actor) as c:
                cur = c.execute(text("SELECT status::text FROM alert WHERE alert_code = :c FOR UPDATE"), {"c": code}).scalar()
                extra = ", assignee = 'inspector', due_at = now() + interval '14 days'" if to == "ASSIGNED_FIELD" else ""
                c.execute(text(f"UPDATE alert SET status = CAST(:s AS alert_status), updated_at = now(){extra} "
                               "WHERE alert_code = :c"), {"s": to, "c": code})
                c.execute(text("""INSERT INTO alert_transition(alert_id, from_status, to_status, reason_code, comment, actor)
                                  SELECT alert_id, CAST(:f AS alert_status), CAST(:t AS alert_status), :r, :cm, :a
                                  FROM alert WHERE alert_code = :c"""),
                          {"f": cur, "t": to, "r": reason, "cm": comment, "a": actor, "c": code})
    seed_users(scopes={"analyst": ["DEMO North", "DEMO South"], "officer": ["DEMO North", "DEMO South"],
                       "officer2": ["DEMO South"], "inspector": ["DEMO North", "DEMO South"],
                       "reviewer": ["DEMO North", "DEMO South"]})
    log.info("loaded synthetic fixtures: %s", stats)
    return stats


# ======================================================================== purge
def purge(data_dir: Path | None = None, quiet: bool = False) -> None:
    """Remove every DEMO row and file. Audit events (append-only) are intentionally left in place."""
    from llw.db import tx
    data_dir = data_dir or settings().data_dir
    demo_alerts = "(SELECT alert_id FROM alert WHERE alert_code LIKE 'DEMO-%')"
    demo_assets = "(SELECT asset_id FROM asset WHERE asset_code LIKE 'DEMO-%')"
    stmts = [
        f"DELETE FROM evidence_item WHERE alert_id IN {demo_alerts}",
        f"DELETE FROM alert_candidate WHERE alert_id IN {demo_alerts}",
        f"DELETE FROM alert_transition WHERE alert_id IN {demo_alerts}",
        f"DELETE FROM review WHERE alert_id IN {demo_alerts}",
        f"DELETE FROM field_inspection WHERE alert_id IN {demo_alerts}",
        f"DELETE FROM referral WHERE alert_id IN {demo_alerts}",
        "UPDATE alert SET merged_into = NULL WHERE alert_code LIKE 'DEMO-%'",
        "DELETE FROM alert WHERE alert_code LIKE 'DEMO-%'",
        f"DELETE FROM change_candidate WHERE asset_id IN {demo_assets}",
        f"DELETE FROM baseline WHERE asset_id IN {demo_assets}",
        f"DELETE FROM observation WHERE asset_id IN {demo_assets}",
        f"DELETE FROM asset_identifier WHERE asset_id IN {demo_assets}",
        f"DELETE FROM asset_source_link WHERE asset_id IN {demo_assets}",
        f"DELETE FROM asset_parcel_link WHERE asset_id IN {demo_assets}",
        "UPDATE asset SET governing_boundary_id = NULL WHERE asset_code LIKE 'DEMO-%'",
        f"UPDATE asset_boundary SET derived_from_boundary_id = NULL WHERE asset_id IN {demo_assets}",
        f"DELETE FROM asset_boundary WHERE asset_id IN {demo_assets}",
        "DELETE FROM asset WHERE asset_code LIKE 'DEMO-%'",
        "DELETE FROM legal_instrument WHERE reference LIKE 'DEMO/%'",
        f"DELETE FROM cell_product WHERE cell_id = '{CELL}'",
        f"DELETE FROM cell_observation WHERE cell_id = '{CELL}'",
        f"DELETE FROM processing_cell WHERE cell_id = '{CELL}'",
        "DELETE FROM pipeline_run WHERE code_version = 'demo-synthetic'",
        "DELETE FROM model_version WHERE name = 'demo-landstate'",
        f"DELETE FROM source_record WHERE snapshot_id IN (SELECT snapshot_id FROM source_snapshot WHERE source_id = '{SOURCE}')",
        f"DELETE FROM source_snapshot WHERE source_id = '{SOURCE}'",
        f"DELETE FROM data_source WHERE source_id = '{SOURCE}'",
        "DELETE FROM admin_unit WHERE code LIKE 'DEMO-%'",
    ]
    with tx(actor="demo-fixtures") as c:
        # alert_transition is append-only (migration 006); DEMO rows only are removed, with the guard lifted inside
        # this one transaction (requires table ownership, i.e. the dev/test role)
        guard = c.execute(text("SELECT 1 FROM pg_trigger WHERE tgname = 'trg_alert_transition_immutable'")).first()
        if guard:
            c.execute(text("ALTER TABLE alert_transition DISABLE TRIGGER trg_alert_transition_immutable"))
        for s in stmts:
            c.execute(text(s))
        if guard:
            c.execute(text("ALTER TABLE alert_transition ENABLE TRIGGER trg_alert_transition_immutable"))
    for p in [data_dir / "ard" / CELL, data_dir / "products" / CELL, *(data_dir / "evidence").glob("DEMO-*"),
              *(data_dir / "cache" / "api" / "chips").glob("DEMO-*")]:
        shutil.rmtree(p, ignore_errors=True)
    if not quiet:
        print("purged DEMO fixtures (rows + files); audit_event rows are append-only and were kept")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db-url", help="target DB (default: llw_demo on the configured server)")
    ap.add_argument("--in-place", action="store_true",
                    help="use the configured LLW_DB_URL database (only if it holds no real assets)")
    ap.add_argument("--purge", action="store_true", help="remove DEMO rows and files")
    ap.add_argument("--drop-db", action="store_true", help="drop the separate demo database entirely")
    a = ap.parse_args()
    url = settings().db_url if a.in_place else (a.db_url or demo_db_url())
    if a.drop_db:
        import psycopg
        u = make_url(url)
        if u.database in ("llw",) or a.in_place:
            raise SystemExit("refusing to drop the main database")
        with psycopg.connect(_pg_dsn(u.set(database="postgres").render_as_string(hide_password=False)),
                             autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{u.database}" WITH (FORCE)')
        for p in [settings().data_dir / "ard" / CELL, settings().data_dir / "products" / CELL,
                  *(settings().data_dir / "evidence").glob("DEMO-*")]:
            shutil.rmtree(p, ignore_errors=True)
        print(f"dropped database {u.database} and DEMO files")
        return
    if not a.in_place:
        if ensure_database(url):
            print(f"created database {make_url(url).database}")
    use_database(url)
    if a.purge:
        purge()
        return
    stats = load(in_place_ok=False)
    safe = make_url(url).render_as_string(hide_password=True)
    print(f"loaded synthetic fixtures into {safe}: {stats}")
    print(f"run the API against it (password redacted):\n  LLW_DB_URL={safe} .venv/bin/uvicorn llw.api.main:app --port 8000")


if __name__ == "__main__":
    main()
