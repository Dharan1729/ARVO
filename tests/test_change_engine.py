"""End-to-end change-engine behaviour on synthetic ARD (no DB): seasonal drawdown, permanent fill, transient
artefact, zones incl. uncertainty band, MMU, cross-month tracking, no-observation months, drought guard."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # venv editable .pth may be skipped (macOS hidden flag)

import pickle
from datetime import date

import numpy as np
import pytest

from llw.change import synthetic as SY
from llw.change.alerts import plan_alerts
from llw.change.baseline import compute_baseline
from llw.change.config import _merge, load_config
from llw.change.presets import V0_FAST_PERSISTENCE
from llw.change.detect import Detector
from llw.change.io import build_cache, build_geometry, month_range

END = date(2025, 6, 1)


def _run(tmp, sc, preset=V0_FAST_PERSISTENCE, **ov):
    cell, assets = SY.write_ard(sc, tmp)
    cfg = load_config(mode="index", overrides=_merge(preset or {}, ov))
    geo = build_geometry(cell, assets, cfg)
    cache, _ = build_cache(geo, cfg, tmp, with_ml=False)
    bl, _ = compute_baseline(geo, cache, cfg)
    det = Detector(geo, cache, bl, cfg, 0.9)
    months, alerts = [], []

    def on_month(res, tracks):
        plans, _ = plan_alerts(tracks, res.touched, res.month, cfg, cell.cell_id)
        alerts.extend((res.month, p.action, p.track.key, p.provisional) for p in plans)
        months.append(res)

    tracks = det.run(month_range(bl.monitor_start, END), on_month=on_month)
    return dict(cell=cell, cfg=cfg, geo=geo, cache=cache, bl=bl, det=det, tracks=tracks, months=months,
                alerts=alerts)


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("syn"), SY.default_scenario())


def _pos(geo, rows, cols):
    W = geo.cell.width
    rr, cc = np.mgrid[rows[0]:rows[1], cols[0]:cols[1]]
    p = geo.pos_of_flat[(rr * W + cc).ravel()]
    return p[p >= 0]


def _track_at(r, rows, cols):
    p = _pos(r["geo"], rows, cols)
    return [t for t in r["tracks"] if np.intersect1d(t.footprint, p).size]


def test_seasonal_drawdown_no_alert(run):
    lake_a = [t for t in run["tracks"] if t.asset_idx == 0]
    # the only lake-A track is the one-date artefact, never alerted
    assert all(t.state == "TRANSIENT" and t.alert_code is None for t in lake_a)
    # drawdown was logged as seasonal (FR-C5) in the dry months
    am = [a for res in run["months"] for a in res.asset_months if a.asset_idx == 0 and a.month.month == 5]
    assert am and all(a.seasonal_dry_m2 > 0 for a in am)


def test_permanent_fill_alerted_after_k_obs(run):
    ts = _track_at(run, (24, 29), (84, 89))
    assert len(ts) == 1
    t = ts[0]
    assert t.change_type == "FILL" and t.to_class == "F" and t.from_class == "W"
    assert t.zone == "INSIDE_GOVERNING"
    assert t.alert_code is not None and t.alert_month == date(2024, 2, 1)
    assert t.n_support >= 2 and t.state == "ALERTED"
    assert t.first_seen >= date(2024, 2, 1)
    # survived the 2024 monsoon refill
    assert t.confirmed
    new = [a for a in run["alerts"] if a[1] == "NEW" and a[2] == t.key]
    assert len(new) == 1 and new[0][3] is False


@pytest.fixture(scope="module")
def run_tuned(tmp_path_factory):
    """Same scenario under the calibrated defaults in config/change.yaml (no preset)."""
    return _run(tmp_path_factory.mktemp("syn_tuned"), SY.default_scenario(), preset=None)


def test_tuned_defaults_alert_fill_only_once_monsoon_confirmed(run_tuned):
    ts = _track_at(run_tuned, (24, 29), (84, 89))
    assert len(ts) == 1
    t = ts[0]
    assert t.change_type == "FILL" and t.confirmed and t.state == "ALERTED"
    # BUILT/FILL need confirmed-persistence: alert no earlier than the first wet-season month after onset
    assert t.alert_month >= date(2024, 7, 1)
    # one-date artefacts are still never alerted
    art = _track_at(run_tuned, (27, 32), (27, 32))
    assert all(x.alert_code is None for x in art)


def test_transient_artefact(run):
    ts = _track_at(run, (27, 32), (27, 32))
    assert len(ts) == 1
    t = ts[0]
    assert t.state == "TRANSIENT" and t.alert_code is None
    assert t.n_support == 1 and t.n_contra >= 1


def test_zone_buffer_and_uncertainty_band(run):
    buf = _track_at(run, (43, 45), (88, 91))
    edge = _track_at(run, (17, 19), (89, 92))
    assert len(buf) == 1 and buf[0].zone == "INSIDE_BUFFER" and buf[0].change_type == "BUILT"
    assert len(edge) == 1 and edge[0].zone == "BOUNDARY_UNCERTAIN"
    assert "INSIDE_GOVERNING" not in edge[0].zone_areas
    assert buf[0].alert_code and edge[0].alert_code


def test_min_mapping_unit(run):
    assert _track_at(run, (34, 36), (94, 96)) == []


def test_tracking_growth_no_duplicates(run):
    t = _track_at(run, (24, 29), (84, 92))
    assert len(t) == 1                                   # growth in April updated the same candidate (FR-C8)
    assert t[0].area_m2 == pytest.approx(40 * 100.0)
    assert len([a for a in run["alerts"] if a[1] == "NEW"]) == 3   # fill, buffer built, edge built
    keys = [a[2] for a in run["alerts"] if a[1] == "NEW"]
    assert len(keys) == len(set(keys))


def test_observation_status_with_s1(run):
    st = {(a.asset_idx, a.month): a.status for res in run["months"] for a in res.asset_months}
    assert st[(1, date(2024, 8, 1))] == "S1_ONLY"
    assert st[(1, date(2024, 2, 1))] == "OBSERVED"


def test_no_observation_month_recorded(tmp_path):
    sc = SY.default_scenario(with_s1=False, end=date(2024, 10, 31))
    r = _run(tmp_path, sc)
    st = {(a.asset_idx, a.month): a for res in r["months"] for a in res.asset_months}
    for m in (7, 8, 9):
        a = st[(1, date(2024, m, 1))]
        assert a.status == "NO_OBSERVATION" and a.s2_usable_obs == 0 and a.s1_obs == 0
    # every asset × month has an explicit status (AC-4)
    months = month_range(r["bl"].monitor_start, END)
    assert len(st) == 2 * len(months)


def test_drought_year_is_seasonal(tmp_path):
    sc = SY.default_scenario(drought_years=(2024,), end=date(2024, 12, 31))
    sc.events = []
    r = _run(tmp_path, sc)
    am = {a.month: a for res in r["months"] for a in res.asset_months if a.asset_idx == 0}
    assert am[date(2024, 4, 1)].seasonal_basin_dry
    assert not any(t.asset_idx == 0 and t.change_type == "WATER_LOSS" and t.alert_code for t in r["tracks"])


def test_replay_deterministic_and_snapshot_resume(run):
    det = run["det"]
    months = month_range(run["bl"].monitor_start, END)
    split = months.index(date(2024, 3, 1))
    det._next_tid = 1
    det._refilled = {}
    a = det.run(months[:split])
    snap = pickle.loads(pickle.dumps((a, det._next_tid)))
    b = det.run(months[split:], snap[0])
    full = run["tracks"]
    sig = lambda ts: sorted((t.key, t.state, t.change_type, t.footprint.size, t.n_support, t.n_contra) for t in ts)
    # plan_alerts mutates state to ALERTED in the fixture run; normalise
    norm = lambda ts: [(k, "PERSISTENT" if s == "ALERTED" else s, *rest) for k, s, *rest in sig(ts)]
    assert norm(b) == norm(full)
