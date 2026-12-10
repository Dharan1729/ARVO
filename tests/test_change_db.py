"""DB integration of the change engine inside a transaction that is always rolled back:
candidates/alerts/links/month-status rows, alert codes, FR-C9 status rows, idempotent re-run, and that
human-touched alerts survive re-runs without duplication. Also renders an evidence package (files only)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uuid
from datetime import date

import pytest
import shapely
from sqlalchemy import text

from llw.change import synthetic as SY
from llw.change.alerts import cleanup_for_rerun, write_alerts, write_asset_months
from llw.change.baseline import asset_baseline_stats, compute_baseline
from llw.change.config import load_config
from llw.change.presets import V0_FAST_PERSISTENCE
from llw.change.detect import Detector
from llw.change.evidence import KINDS, render_alert
from llw.change.io import build_cache, build_geometry, month_range, to_wgs84

END = date(2025, 3, 1)


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("syndb")
    sc = SY.default_scenario(end=date(2025, 3, 31))
    cell, assets = SY.write_ard(sc, tmp)
    cfg = load_config(mode="index", overrides=V0_FAST_PERSISTENCE)
    geo = build_geometry(cell, assets, cfg)
    cache, _ = build_cache(geo, cfg, tmp, with_ml=False)
    bl, _ = compute_baseline(geo, cache, cfg)
    return dict(tmp=tmp, cell=cell, cfg=cfg, geo=geo, cache=cache, bl=bl)


@pytest.fixture()
def conn():
    try:
        from llw.db import engine
        c = engine().connect()
        ok = c.execute(text("SELECT to_regclass('asset_month_status')")).scalar()
        c.rollback()
        if not ok:
            pytest.skip("migration 005_change.sql not applied")
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"DB not available: {e}")
    tr = c.begin()
    yield c
    tr.rollback()
    c.close()


def _register_assets(c, geo):
    for a in geo.assets:
        aid = str(uuid.uuid4())
        code = f"TEST-{uuid.uuid4().hex[:8]}"
        c.execute(text("INSERT INTO asset (asset_id, asset_code, kind, priority, monitoring_state) "
                       "VALUES (CAST(:a AS uuid), :c, 'TANK', 2, 'MONITORED')"), {"a": aid, "c": code})
        g = to_wgs84(a.info.governing, geo.cell)
        bid = c.execute(text("INSERT INTO asset_boundary (asset_id, btype, geom) VALUES (CAST(:a AS uuid), 'MAPPED', "
                             "ST_Multi(ST_GeomFromWKB(decode(:w,'hex'),4326))) RETURNING boundary_id"),
                        {"a": aid, "w": shapely.to_wkb(g, hex=True)}).scalar()
        c.execute(text("UPDATE asset SET governing_boundary_id = :b WHERE asset_id = CAST(:a AS uuid)"), {"a": aid, "b": bid})
        a.info.asset_id, a.info.governing_boundary_id, a.info.asset_code = aid, bid, code


def _replay(c, p):
    det = Detector(p["geo"], p["cache"], p["bl"], p["cfg"], 0.9)
    st = {"alerts_new": 0, "relinked_existing": 0}

    def on_month(res, tracks):
        s = write_alerts(c, p["geo"], tracks, res.touched, res.month, p["cfg"], None)
        write_asset_months(c, p["geo"], res.asset_months, p["cfg"].engine_key, None)
        for k in st:
            st[k] += s.get(k, 0)
    tracks = det.run(month_range(p["bl"].monitor_start, END), on_month=on_month)
    return tracks, st


def test_db_alerts_status_and_idempotency(conn, prepared):
    p = prepared
    _register_assets(conn, p["geo"])
    ids = [a.info.asset_id for a in p["geo"].assets]
    tracks, st = _replay(conn, p)
    alerts = conn.execute(text("SELECT alert_code, change_type, zone::text, severity_label, provisional, summary, "
                               "governing_boundary_id FROM alert WHERE cell_id = 'T01' ORDER BY alert_code")).all()
    assert [a.alert_code for a in alerts] == ["ALR-2024-02-T01-0001", "ALR-2024-05-T01-0001", "ALR-2024-05-T01-0002"]
    assert {a.change_type for a in alerts} == {"FILL", "BUILT"}
    assert alerts[0].zone == "INSIDE_GOVERNING" and alerts[0].severity_label == "High"
    assert "earth fill" in alerts[0].summary
    n_links = conn.execute(text("SELECT count(*) FROM alert_candidate ac JOIN alert al USING (alert_id) "
                                "WHERE al.cell_id='T01'")).scalar()
    assert n_links == 3
    cands = conn.execute(text("SELECT track_key, state FROM change_candidate WHERE cell_id='T01' AND engine_key=:e"),
                         {"e": p["cfg"].engine_key}).all()
    assert len(cands) == len({c.track_key for c in cands}) == len(tracks)
    assert "TRANSIENT" in {c.state for c in cands}
    # FR-C9: one status row per asset × month
    n_months = len(month_range(p["bl"].monitor_start, END))
    rows = conn.execute(text("SELECT asset_id::text, month, status FROM asset_month_status WHERE asset_id = ANY(CAST(:a AS uuid[]))"),
                        {"a": ids}).all()
    assert len(rows) == 2 * n_months
    assert {r.status for r in rows if r.month == date(2024, 8, 1)} == {"S1_ONLY"}
    audit = conn.execute(text("SELECT count(*) FROM audit_event WHERE entity='alert' AND action='CREATE' AND "
                              "entity_id IN (SELECT alert_id::text FROM alert WHERE cell_id='T01')")).scalar()
    assert audit == 3

    # ---- re-run: untouched alerts are replaced, never duplicated
    keep = cleanup_for_rerun(conn, "T01", p["cfg"].engine_key, p["bl"].monitor_start, set(), True)
    assert keep["alerts_deleted"] == 3 and keep["alerts_kept_touched"] == 0
    _replay(conn, p)
    codes = conn.execute(text("SELECT alert_code FROM alert WHERE cell_id='T01' ORDER BY 1")).scalars().all()
    assert codes == [a.alert_code for a in alerts]

    # ---- a human triages one alert → it survives the next re-run and is re-linked, not duplicated
    conn.execute(text("UPDATE alert SET status='TRIAGED' WHERE alert_code='ALR-2024-02-T01-0001'"))
    keep = cleanup_for_rerun(conn, "T01", p["cfg"].engine_key, p["bl"].monitor_start, set(), True)
    assert keep["alerts_kept_touched"] == 1 and keep["alerts_deleted"] == 2
    _, st2 = _replay(conn, p)
    assert st2["relinked_existing"] == 1
    rows = conn.execute(text("SELECT alert_code, status::text FROM alert WHERE cell_id='T01' ORDER BY 1")).all()
    assert len(rows) == 3 and ("ALR-2024-02-T01-0001", "TRIAGED") in [(r.alert_code, r.status) for r in rows]


def test_evidence_package_files(prepared):
    p = prepared
    det = Detector(p["geo"], p["cache"], p["bl"], p["cfg"], 0.9)
    tracks = det.run(month_range(p["bl"].monitor_start, END))
    t = next(t for t in tracks if t.change_type == "FILL" and t.state != "TRANSIENT")
    from llw.change.detect import polygonize
    alert = {"alert_code": "ALR-TEST-T01-0001", "asset_code": p["geo"].assets[t.asset_idx].info.asset_code,
             "geom_cell": polygonize(p["geo"], t.footprint), "supporting_obs": t.support_dates("S2"),
             "first_seen": t.first_seen, "last_seen": t.last_seen, "monitoring_month": date(2024, 2, 1)}
    stats = asset_baseline_stats(p["geo"], p["bl"], p["cache"], "index")[alert["asset_code"]]
    items = render_alert(alert, p["geo"], p["cache"], p["bl"], p["cfg"], stats,
                         {date(2024, 8, 1): "S1_ONLY"}, p["tmp"])
    kinds = {i["kind"] for i in items}
    assert kinds == set(KINDS)
    before = next(i for i in items if i["kind"] == "CHIP_BEFORE")["obs_date"]
    after = next(i for i in items if i["kind"] == "CHIP_AFTER")["obs_date"]
    assert before <= p["bl"].ref_end and after >= t.first_seen
    assert abs(before.month - after.month) in (0, 1, 11)                 # same season
    for i in items:
        assert Path(i["path"]).exists() and len(i["sha256"]) == 64
