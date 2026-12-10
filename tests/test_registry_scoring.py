"""Scoring, decision bands, one-to-one assignment, kind/priority rules, geometry repair."""
import pandas as pd
import pytest
import shapely

from llw.registry import scoring as S
from llw.registry.common import polygonal_make_valid
from llw.registry.reconcile import _greedy, compute_priority, infer_kind


def test_thresholds_are_the_specified_ones():
    assert (S.ACCEPT, S.REJECT) == (0.75, 0.30)


def test_decide_bands():
    assert S.decide(0.75) == "ACCEPTED"
    assert S.decide(0.7499) == "PROPOSED"
    assert S.decide(0.30) == "PROPOSED"
    assert S.decide(0.2999) == "REJECTED"


def test_polygon_score_geometry_only():
    assert S.polygon_score(1.0, 1.0) == 1.0
    assert S.polygon_score(0.0, 0.0) == 0.0
    # IoU at IOU_REF counts as full geometric agreement
    assert S.polygon_score(S.IOU_REF, 1.0) == 1.0
    # median name-agreeing L34 pair (IoU 0.53, containment 0.80) is accepted
    assert S.decide(S.polygon_score(0.53, 0.80)) == "ACCEPTED"
    # sliver against a neighbour is rejected
    assert S.decide(S.polygon_score(0.03, 0.10)) == "REJECTED"
    # a fragment fully inside a much larger outline needs review
    assert S.decide(S.polygon_score(0.10, 1.0)) == "PROPOSED"


def test_polygon_score_missing_components_are_renormalised():
    geo = S.polygon_score(0.4, 0.7)
    assert S.polygon_score(0.4, 0.7, None, None) == geo
    assert S.polygon_score(0.4, 0.7, 1.0, 1.0) > geo
    assert S.polygon_score(0.4, 0.7, 0.0, 0.0) < geo
    # exact weighted mean with all components
    exp = (0.45 * min(1, 0.4 / 0.6) + 0.35 * 0.7 + 0.10 * 0.5 + 0.10 * 1.0) / 1.0
    assert S.polygon_score(0.4, 0.7, 0.5, 1.0) == pytest.approx(exp, abs=1e-4)


def test_polygon_score_rejects_out_of_range():
    with pytest.raises(ValueError):
        S.polygon_score(1.2, 0.5)


def test_point_score():
    assert S.point_score(0.0, 1.0) == 1.0
    assert S.point_score(30.0, None) == 0.0
    assert S.point_score(15.0, None) == pytest.approx(0.5)
    assert S.decide(S.point_score(0.0, 0.3)) == "PROPOSED"       # inside but village disagrees
    assert S.decide(S.point_score(40.0, 1.0)) == "PROPOSED"      # beyond 30 m: distance contributes 0
    with pytest.raises(ValueError):
        S.point_score(-1)


def test_hmda_score():
    assert S.hmda_score(1.0, 1.0) == 1.0
    assert S.hmda_score(0.6, 0.8) == pytest.approx(0.68)


def test_greedy_is_one_to_one_and_flags_conflicts():
    pairs = pd.DataFrame({"ia": [0, 0, 1, 2], "ir": [10, 11, 10, 12], "score": [0.95, 0.80, 0.90, 0.2]})
    res = {pairs.loc[i, "ia"] * 100 + pairs.loc[i, "ir"]: (d, e) for i, d, e in _greedy(pairs)}
    assert res[10][0] == "ACCEPTED"                 # asset 0 ↔ record 10 (best)
    assert res[11][0] == "PROPOSED" and "conflict" in res[11][1]   # asset 0 already has a record
    assert res[110][0] == "PROPOSED" and "conflict" in res[110][1]  # record 10 already taken
    assert res[212][0] == "REJECTED"


def test_infer_kind():
    assert infer_kind("TGRAC_TIS_L29", {"WBC": "Reservoirs"}, ["Pedda Cheruvu"]) == "RESERVOIR"
    assert infer_kind("TGRAC_TIS_L29", {"WBC": "Other Tanks"}, ["Rajamma Kunta"]) == "KUNTA"
    assert infer_kind("TGRAC_TIS_L29", {"WBC": "M I Tanks"}, []) == "TANK"
    assert infer_kind("TGRAC_TIS_L34", {"T_TYPE": " "}, ["Kotha Cheru"]) == "TANK"
    assert infer_kind("TGIIC_BASE_L14", {"Descr_2": "Lakes/Ponds"}, []) == "LAKE"
    assert infer_kind("TGIIC_BASE_L14", {"Descr_2": "Reservoir/Tanks"}, []) == "TANK"


def test_priority():
    assert compute_priority("GHMC", ["Live"], False) == 1
    assert compute_priority(None, ["Live", "Partially Encroached - Built-up"], False) == 1
    assert compute_priority(None, ["Totally Encroached - Agriculture"], False) == 2
    assert compute_priority(None, ["Live", "Live"], True) == 2
    assert compute_priority(None, ["Live", "Live"], False) == 3


def test_polygonal_make_valid_repairs_and_counts():
    bowtie = shapely.Polygon([(0, 0), (2, 2), (2, 0), (0, 2), (0, 0)])
    ok = shapely.box(0, 0, 1, 1)
    out, n_rep, n_empty = polygonal_make_valid([bowtie, ok, None])
    assert n_rep == 1 and n_empty == 0
    assert out[0].geom_type == "MultiPolygon" and out[0].is_valid and out[0].area == pytest.approx(2.0)
    assert out[1].equals(ok) and out[1].geom_type == "MultiPolygon"
    assert out[2] is None
