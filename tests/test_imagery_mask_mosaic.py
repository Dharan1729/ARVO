"""Valid-mask and mosaic logic on synthetic arrays."""
import numpy as np

from llw.imagery.s1_ard import mosaic_first_finite, to_db
from llw.imagery.s2_ard import BAD_SCL, mosaic, mosaic_index, scl_clear, valid_mask


def test_scl_clear_classes():
    scl = np.arange(12, dtype=np.uint8)
    clear = scl_clear(scl)
    assert set(np.flatnonzero(~clear)) == set(BAD_SCL) == {0, 1, 3, 8, 9, 10}
    assert set(np.flatnonzero(clear)) == {2, 4, 5, 6, 7, 11}


def test_valid_mask_requires_all_bands_positive():
    scl = np.array([[4, 4, 9, 6]], np.uint8)
    refl = np.ones((10, 1, 4), np.uint16) * 500
    refl[3, 0, 1] = 0                     # one band nodata
    v = valid_mask(scl, refl)
    np.testing.assert_array_equal(v, [[True, False, False, True]])


def test_mosaic_index_prefers_clear_then_data():
    # granule 0: cloudy left, clear right; granule 1: clear left, nodata right
    g0 = np.array([[9, 9, 4, 4]], np.uint8)
    g1 = np.array([[5, 0, 0, 0]], np.uint8)
    g1[0, 1] = 8                           # pixel 1: both cloudy -> first with data (g0)
    idx = mosaic_index([g0, g1])
    np.testing.assert_array_equal(idx, [[1, 0, 0, 0]])
    g2 = np.zeros((1, 4), np.uint8)
    np.testing.assert_array_equal(mosaic_index([g2]), [[255, 255, 255, 255]])


def test_mosaic_composes_from_index():
    idx = np.array([[0, 1, 255]], np.uint8)
    a = np.full((2, 1, 3), 10, np.uint16)
    b = np.full((2, 1, 3), 20, np.uint16)
    out = mosaic({0: a, 1: b}, idx, 2)
    np.testing.assert_array_equal(out[:, 0], [[10, 20, 0], [10, 20, 0]])


def test_s1_to_db_and_mosaic():
    lin = np.array([[1.0, 0.1, 0.0, -32768.0, np.nan]], np.float32)
    db, nonpos = to_db(lin)
    np.testing.assert_allclose(db[0, :2], [0.0, -10.0], atol=1e-6)
    assert np.isnan(db[0, 2:]).all()
    assert nonpos == 1                    # the 0.0 value (nodata and NaN are not counted)
    s0 = np.array([[[1.0, np.nan, np.nan]], [[2.0, 5.0, np.nan]]], np.float32)   # VV, VH
    s1 = np.array([[[9.0, 3.0, np.nan]], [[9.0, 4.0, 7.0]]], np.float32)
    out = mosaic_first_finite([s0, s1])
    np.testing.assert_array_equal(out[:, 0, 0], [1.0, 2.0])     # s0 complete -> s0
    np.testing.assert_array_equal(out[:, 0, 1], [3.0, 4.0])     # s0 partial, s1 complete -> s1
    assert np.isnan(out[0, 0, 2]) and out[1, 0, 2] == 7.0       # nobody complete -> first with any
