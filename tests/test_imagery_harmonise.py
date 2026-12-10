"""S2 radiometric harmonisation (processing baseline >= 04.00 BOA offset)."""
import numpy as np

from llw.imagery.s2_ard import OFFSET, boa_offset, empirical_offset, harmonise


def test_boa_offset_rules():
    c1, old = "sentinel-2-c1-l2a", "sentinel-2-l2a"
    assert boa_offset({"s2:processing_baseline": "05.00"}, c1) == 1000      # c1 reprocessing keeps raw DN
    assert boa_offset({"s2:processing_baseline": "05.11"}, c1) == 1000
    assert boa_offset({"s2:processing_baseline": "02.14"}, old) == 0         # pre-04.00: no offset
    assert boa_offset({"s2:processing_baseline": "04.00", "earthsearch:boa_offset_applied": True}, old) == 0
    assert boa_offset({"s2:processing_baseline": "04.00", "earthsearch:boa_offset_applied": False}, old) is None
    assert boa_offset({"s2:processing_baseline": "05.11"}, old) is None      # ambiguous -> data decide
    assert boa_offset({"s2:processing_baseline": "05.09"}, "other") == 1000
    assert boa_offset({"s2:processing_baseline": "05.09", "earthsearch:boa_offset_applied": True}, "other") == 0
    assert boa_offset({}, c1) == 0                                            # unknown baseline -> treated as old


def test_empirical_thresholds_match_measured_separation():
    """Measured (98 items of known state): with offset p5 min-band DN >= 1083, without <= 928."""
    from llw.imagery.s2_ard import empirical_offset as eo
    for v, expect in [(1083, 1000), (1445, 1000), (928, 0), (9, 0), (1000, None)]:
        a = np.full((10, 1, 30000), v, np.uint16)
        assert eo(a, np.ones((1, 30000), bool))[0] == expect


def test_harmonise_values():
    dn = np.array([0, 1, 999, 1000, 1001, 1500, 11000, 65535], np.uint16)
    out, clipped = harmonise(dn, OFFSET)
    assert out.dtype == np.uint16
    # 0 stays nodata; valid DN <= offset -> 1 (non-positive reflectance kept valid, not nodata)
    np.testing.assert_array_equal(out, [0, 1, 1, 1, 1, 500, 10000, 64535])
    assert clipped == 3
    same, c = harmonise(dn, 0)
    np.testing.assert_array_equal(same, dn)
    assert c == 0


def _scene(offset: int, n=40000, seed=0):
    rng = np.random.default_rng(seed)
    refl = rng.uniform(200, 3500, (10, n))            # reflectance x 1e4
    refl[:, : n // 33] = rng.uniform(5, 300, (10, n // 33))   # 3 % dark water pixels
    refl[2, n // 10: n // 2] = rng.uniform(150, 700, n // 2 - n // 10)  # vegetation red
    return (refl + offset).astype(np.uint16)[:, None, :], np.ones((1, n), bool)


def test_empirical_offset_detects_both_states():
    a, m = _scene(0)
    off, stat = empirical_offset(a, m)
    assert off == 0 and stat <= 960
    a, m = _scene(1000)
    off, stat = empirical_offset(a, m)
    assert off == 1000 and stat >= 1060


def test_empirical_offset_inconclusive_when_few_pixels():
    a, m = _scene(1000, n=5000)
    assert empirical_offset(a, m) == (None, None)


def test_harmonised_series_consistent():
    """Same surface observed pre-2022 (old collection, no offset) and post-2022 (c1, +1000) harmonises equal."""
    true = np.array([[120, 340, 2500]], np.uint16)
    pre, _ = harmonise(true, boa_offset({"s2:processing_baseline": "02.14"}, "sentinel-2-l2a"))
    post, _ = harmonise(true + 1000, boa_offset({"s2:processing_baseline": "05.10"}, "sentinel-2-c1-l2a"))
    np.testing.assert_array_equal(pre, post)
