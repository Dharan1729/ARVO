"""Evaluation helpers: Wilson interval, TGRAC status parsing, label import (precision / recall estimate)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import geopandas as gpd
import pytest
from shapely.geometry import Point

from llw.change import evaluate as E


def test_wilson_and_status_parsing():
    lo, hi = E.wilson(8, 10)
    assert 0.44 < lo < 0.8 < hi < 0.98
    assert E._short("Partially Encroached - Built-up") == "Built(P)"
    assert E._short("Totally Encroached - Agriculture") == "Agri(T)"
    assert E._ref_transition({"WBS_2011": "Live", "WBS_2023": "Live"}) == ("Live", "Live")


def test_import_labels(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "settings", lambda: type("S", (), {"data_dir": tmp_path})())
    p = tmp_path / "labels.gpkg"
    a = gpd.GeoDataFrame({"alert_code": [f"A{i}" for i in range(10)], "change_type": ["BUILT"] * 5 + ["FILL"] * 5,
                          "severity": [0.9 - i * 0.05 for i in range(10)], "confidence": [0.8] * 10,
                          "label_is_real_change": ["yes"] * 7 + ["no"] * 3},
                         geometry=[Point(i, 0) for i in range(10)], crs="EPSG:4326")
    a.to_file(p, layer="alerts_to_label", driver="GPKG")
    s = gpd.GeoDataFrame({"asset_code": [f"X{i}" for i in range(10)], "sampling_weight": [10.0] * 10,
                          "label_has_new_change": ["yes"] + ["no"] * 9}, geometry=[Point(i, 1) for i in range(10)],
                         crs="EPSG:4326")
    s.to_file(p, layer="assets_to_audit", driver="GPKG")
    r = E.import_labels(p)
    assert r["precision"] == pytest.approx(0.7) and r["precision_at_10"] == pytest.approx(0.7)
    assert r["estimated_missed_events"] == pytest.approx(10.0)
    assert r["recall_estimate"] == pytest.approx(7 / 17, abs=1e-3)
