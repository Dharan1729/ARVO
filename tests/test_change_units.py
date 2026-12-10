"""Unit tests: index land-state rules, S1 Otsu, fusion, harmonic breaks, zone rasters, scoring, alert planning."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import date, timedelta

import numpy as np
import pytest

from llw.change import landstate as LS
from llw.change import scoring as SC
from llw.change import synthetic as SY
from llw.change import trajectory as TR
from llw.change.alerts import plan_alerts, summary_text
from llw.change.config import _merge, load_config
from llw.change.presets import V0_FAST_PERSISTENCE
from llw.change.detect import Track, polygonize
from llw.change.io import Z_BAND, Z_BUF, Z_GOV, Z_OUTER, build_geometry
from llw.ml import classes as C

CFG = load_config(mode="index", overrides=V0_FAST_PERSISTENCE)


def _feat(name):
    sig = SY.SIG[name]
    b = {n: np.array([v]) for n, v in zip(["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12"], sig)}
    b["SCL"] = np.array([SY.SCL[name]])
    return LS.s2_features(b)


@pytest.mark.parametrize("name,cls,bright", [("W", C.W, False), ("V", C.V, False), ("S", C.S, False),
                                              ("FILL", C.S, True), ("I", C.I, False)])
def test_index_rules(name, cls, bright):
    f = _feat(name)
    st, cf = LS.index_state_raw(f, CFG["landstate"])
    assert st[0] == cls
    assert 128 <= cf[0] <= 255
    assert bool(LS.bright_flag(f, CFG["landstate"])[0]) == bright


def test_invalid_scl_masked():
    b = {n: np.array([1000]) for n in LS.S2_NEEDED}
    b["SCL"] = np.array([9])
    st, cf = LS.index_state_raw(LS.s2_features(b), CFG["landstate"])
    assert st[0] == C.IGNORE and cf[0] == 0


def test_wv_rule_needs_history_and_moisture():
    st = np.array([C.V, C.V, C.V], np.uint8)
    mndwi = np.array([-10, -10, -50], np.int8)         # ×100
    hist = np.array([0.6, 0.0, 0.6], np.float32)
    out = LS.apply_wv_rule(st, mndwi, hist, CFG["landstate"], 100.0)
    assert out.tolist() == [C.WV, C.V, C.V]


def test_s1_otsu_adapts_and_falls_back():
    rng = np.random.default_rng(0)
    vv = np.concatenate([rng.normal(-23, 1, 400), rng.normal(-9, 1.5, 600)]).astype(np.float32)
    thr, fitted = LS.s1_asset_threshold(vv, CFG["landstate"])
    assert fitted and -20 < thr < -12
    thr2, fitted2 = LS.s1_asset_threshold(rng.normal(-9, 1.0, 1000).astype(np.float32), CFG["landstate"])
    assert not fitted2 and thr2 == CFG["landstate"]["s1_vv_default_db"]
    code = LS.s1_water(np.array([-25, -5, np.nan], np.float32), np.full(3, thr, np.float32))
    assert code.tolist() == [LS.S1_WATER, LS.S1_DRY, LS.S1_INVALID]


def test_fusion_prefers_s2():
    s2 = np.array([C.S, C.IGNORE, C.IGNORE], np.uint8)
    s1 = np.array([LS.S1_WATER, LS.S1_WATER, LS.S1_INVALID], np.uint8)
    valid, wet = LS.fuse_wet(s2, s1)
    assert valid.tolist() == [True, True, False] and wet.tolist() == [False, True, False]


def test_harmonic_seasonal_no_break_step_break():
    d0 = date(2019, 1, 1)
    dates = [d0 + timedelta(days=8 * i) for i in range(320)]
    ords = np.array([d.toordinal() for d in dates])
    t = (ords - ords[0]) / 365.25
    rng = np.random.default_rng(1)
    seasonal = 0.4 * np.sin(2 * np.pi * t) + 0.1 * np.cos(4 * np.pi * t)
    y = np.stack([seasonal, seasonal.copy()], axis=1) + rng.normal(0, 0.02, (len(dates), 2))
    step_at = date(2024, 3, 1)
    y[[d >= step_at for d in dates], 1] -= 0.6                    # permanent drop in pixel 1
    ref = np.array([d <= date(2022, 12, 31) for d in dates])
    mon = ~ref
    X = TR.design(ords, 2, False, int(ords[0]))
    w = np.ones_like(y, np.float32)
    coef, rmse, nobs = TR.fit(y[ref].astype(np.float32), w[ref], X[ref], 1e-3, 12, 0.05)
    st, cf, sg = TR.scan_breaks(y.astype(np.float32), np.ones_like(y, bool), X @ coef.T, rmse, mon, 3, 3.0)
    assert cf[0] == -1                                             # seasonal cycle only → no break
    assert cf[1] >= 0 and dates[st[1]] >= step_at and (dates[st[1]] - step_at).days < 20 and sg[1] == -1


def test_zone_raster_and_ownership():
    sc = SY.Scenario()
    geo = build_geometry(sc.cell(), SY.assets(sc), CFG)
    W = sc.W
    pos = lambda r, c: geo.pos_of_flat[r * W + c]
    z = lambda r, c: int(geo.zone[pos(r, c)])
    assert z(30, 90) == Z_GOV                    # lake B centre
    assert z(41, 89) == Z_BAND and z(42, 89) == Z_BAND   # ±1 px around the bottom edge
    assert z(43, 89) == Z_BUF and z(44, 89) == Z_BUF
    assert z(50, 89) == Z_OUTER                  # within 100 m beyond the buffer
    assert pos(0, 60) == -1 or geo.zone[pos(0, 60)] in (Z_OUTER,)
    assert geo.owner[pos(30, 90)] == 1 and geo.owner[pos(30, 30)] == 0
    # every governing pixel is owned and zoned GOV or BAND
    for a in geo.assets:
        assert set(np.unique(geo.zone[a.gov_pos])) <= {Z_GOV, Z_BAND}


def test_zone_label_rules():
    # primary zone = largest share (QA B2), ties to the legally more important zone, tiny zones ignored
    assert SC.zone_label({"INSIDE_GOVERNING": 300, "INSIDE_BUFFER": 900}, 200) == "INSIDE_BUFFER"
    assert SC.zone_label({"INSIDE_GOVERNING": 900, "INSIDE_BUFFER": 300}, 200) == "INSIDE_GOVERNING"
    assert SC.zone_label({"INSIDE_GOVERNING": 400, "ADJACENT_OUTER": 400}, 200) == "INSIDE_GOVERNING"
    assert SC.zone_label({"INSIDE_GOVERNING": 100, "BOUNDARY_UNCERTAIN": 400}, 200) == "BOUNDARY_UNCERTAIN"
    assert SC.zone_label({"ADJACENT_OUTER": 600}, 200) == "ADJACENT_OUTER"
    assert SC.zone_label({"INSIDE_BUFFER": 100}, 200) == "INSIDE_BUFFER"
    assert SC.zone_label({}, 200) == "OUTSIDE"
    # the QA example: 5.24 ha polygon with 4,355 m² inside the lake is not "inside governing"
    qa = {"INSIDE_GOVERNING": 4355, "BOUNDARY_UNCERTAIN": 1700, "INSIDE_BUFFER": 1945, "ADJACENT_OUTER": 44400}
    assert SC.zone_label(qa, 200) == "ADJACENT_OUTER" and SC.inside_m2(qa) == 4355


def test_severity_uses_area_inside_protected_zones():
    sc = CFG["scoring"]
    inside = {"INSIDE_GOVERNING": 5000}
    mostly_out = {"INSIDE_GOVERNING": 4355, "BOUNDARY_UNCERTAIN": 1700, "INSIDE_BUFFER": 1945, "ADJACENT_OUTER": 44400}
    s_in = SC.severity("INSIDE_GOVERNING", "BUILT", 5000, 3, "PERSISTENT", True, sc, 500, zone_areas=inside)
    s_out = SC.severity("ADJACENT_OUTER", "BUILT", 52400, 3, "PERSISTENT", True, sc, 500, zone_areas=mostly_out)
    assert s_in == SC.severity("INSIDE_GOVERNING", "BUILT", 5000, 3, "PERSISTENT", True, sc, 500)  # unchanged if all inside
    assert s_out < s_in and SC.severity_label(s_out, sc) != "High"


def test_severity_and_confidence():
    sc = CFG["scoring"]
    hi = SC.severity("INSIDE_GOVERNING", "BUILT", 600, 3, "PERSISTENT", False, sc, 500)
    lo = SC.severity("ADJACENT_OUTER", "WATER_LOSS", 600, 3, "PERSISTENT", False, sc, 500)
    assert SC.severity_label(hi, sc) == "High" and SC.severity_label(lo, sc) == "Low"
    assert SC.severity("INSIDE_GOVERNING", "BUILT", 5000, 1, "PERSISTENT", True, sc, 500) > hi
    assert SC.confidence(0.9, 1, 0, 1, 0, 0.25) < SC.confidence(0.9, 3, 0, 1, 0, 0.25)
    assert SC.confidence(0.9, 3, 2, 1, 0, 0.25) < SC.confidence(0.9, 3, 0, 1, 0, 0.25)
    assert SC.confidence(0.9, 3, 0, 1, 1.0, 0.25) >= SC.confidence(0.9, 3, 0, 1, 0, 0.25)


def _track(tid, state, sev, conf, ctype="BUILT", zone="INSIDE_GOVERNING", nsup=2):
    t = Track(tid, f"K{tid}", 1, np.arange(10, dtype=np.int32), np.arange(10, dtype=np.int32), date(2024, 1, 5),
              date(2024, 1, 25), state=state, severity=sev, confidence=conf, change_type=ctype, zone=zone,
              to_class="I", from_class="W")
    return t


def test_plan_alerts_budget_rules_and_provisional():
    cfg = load_config(mode="index", overrides=_merge(V0_FAST_PERSISTENCE, {"alerts": {"budget_per_cell_month": 2}}))
    ts = [_track(1, "PERSISTENT", 0.9, 0.9), _track(2, "PERSISTENT", 0.5, 0.5), _track(3, "PERSISTENT", 0.8, 0.8),
          _track(4, "PERSISTENT", 0.9, 0.9, ctype="WATER_LOSS"),      # needs confirmed → not eligible
          _track(5, "PERSISTENT", 0.9, 0.9, zone="OUTSIDE")]
    p6 = _track(6, "NEW", 0.8, 0.4)
    p6.provisional_ok = True
    ts.append(p6)
    plans, st = plan_alerts(ts, [t.tid for t in ts], date(2024, 1, 1), cfg, "C01")
    new = [p for p in plans if p.action == "NEW"]
    assert [p.track.tid for p in new] == [1, 3]            # top-2 by severity × confidence
    assert st["deferred_by_budget"] == 2                   # track 2 and provisional track 6 wait
    assert new[0].alert_code == "ALR-2024-01-C01-0001"
    assert ts[0].state == "ALERTED" and ts[1].state == "PERSISTENT"
    # next month: alerted tracks update, deferred ones compete again
    plans2, st2 = plan_alerts(ts, [1, 2, 3, 6], date(2024, 2, 1), cfg, "C01")
    assert {p.track.tid for p in plans2 if p.action == "UPDATE"} == {1, 3}
    assert {p.track.tid for p in plans2 if p.action == "NEW"} == {2, 6}
    assert [p.provisional for p in plans2 if p.track.tid == 6] == [True]
    # a provisional alert whose track reverts before confirmation stays provisional (evals finding)
    ts[5].state = "TRANSIENT"
    plans3, _ = plan_alerts(ts, [6], date(2024, 3, 1), cfg, "C01")
    assert [p.provisional for p in plans3 if p.track.tid == 6] == [True]


def test_summary_text_and_polygonize():
    sc = SY.Scenario()
    geo = build_geometry(sc.cell(), SY.assets(sc), CFG)
    W = sc.W
    rr, cc = np.mgrid[24:29, 84:89]
    pos = np.sort(geo.pos_of_flat[(rr * W + cc).ravel()])
    g = polygonize(geo, pos)
    assert g.area == pytest.approx(25 * 100.0)
    t = _track(1, "PERSISTENT", 0.8, 0.8, ctype="FILL")
    t.footprint = pos
    t.evidence = []
    t.zone_areas = {"INSIDE_GOVERNING": 1500.0, "ADJACENT_OUTER": 1000.0}
    s = summary_text(t, geo, provisional=False)
    assert "earth fill" in s and "1,500 m² (60%) inside the mapped waterbody boundary" in s, s
    assert "1,000 m² within 100 m outside the buffer" in s and "First seen 2024-01-05" in s
    assert "Not a legal determination" in s and "REVERTED" not in s
    t.state, t.closed_on, t.confirmed = "TRANSIENT", date(2024, 6, 1), True
    s = summary_text(t, geo, provisional=False)
    assert "REVERTED in 2024-06" in s and "still present" not in s


def test_partial_cell_coverage_recorded():
    sc = SY.Scenario()
    assets = SY.assets(sc)
    cell = sc.cell()
    # shift lake A so half of it lies west of the cell grid
    import shapely
    assets[0].governing = shapely.affinity.translate(assets[0].governing, xoff=-300.0)
    assets[0].buffer = assets[0].governing.buffer(30.0)
    geo = build_geometry(cell, assets, CFG)
    a = geo.assets[0]
    assert a.partial and 0.3 < a.coverage < 0.7
    assert geo.stats["partially_covered"] == 1 and assets[0].asset_code in geo.stats["partially_covered_assets"]
    assert not geo.assets[1].partial
    t = _track(1, "PERSISTENT", 0.8, 0.8)
    t.asset_idx, t.evidence = 0, []
    assert "only" in summary_text(t, geo, provisional=False) and "inside processing cell" in summary_text(t, geo, False)
