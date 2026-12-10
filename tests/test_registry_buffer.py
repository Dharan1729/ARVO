"""BUFFER_DERIVED rule (30 m if governing area ≥ 10 ha, else 9 m)."""
import pytest
import shapely

from llw.registry.boundaries import (BUFFER_AREA_THRESHOLD_M2, BUFFER_LARGE_M, BUFFER_SMALL_M,
                                     DERIVATION_RULE_SQL, buffer_distance_m)


def test_threshold_is_10_ha():
    assert BUFFER_AREA_THRESHOLD_M2 == 100_000


@pytest.mark.parametrize("area,dist", [(0, 9), (99_999.99, 9), (100_000, 30), (5_000_000, 30)])
def test_buffer_distance(area, dist):
    assert buffer_distance_m(area) == dist


def test_buffer_distance_rejects_bad_area():
    with pytest.raises(ValueError):
        buffer_distance_m(-1)


def test_buffer_polygon_includes_waterbody_and_ring():
    """Buffer of the governing polygon = waterbody + ring of the rule width (metric CRS)."""
    lake = shapely.box(0, 0, 400, 300)            # 12 ha → 30 m
    d = buffer_distance_m(lake.area)
    buf = lake.buffer(d)
    assert d == BUFFER_LARGE_M
    assert buf.covers(lake)
    ring = buf.difference(lake)
    assert ring.area == pytest.approx(2 * (400 + 300) * d + 3.14159 * d * d, rel=0.01)
    small = shapely.box(0, 0, 100, 100)           # 1 ha → 9 m
    assert buffer_distance_m(small.area) == BUFFER_SMALL_M


def test_rule_text_flags_unverified_go():
    assert "to be verified against GO text" in DERIVATION_RULE_SQL
    assert "No legal force" in DERIVATION_RULE_SQL
