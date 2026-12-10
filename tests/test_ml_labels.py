"""WorldCover mapping, tile naming and label-cleaning rules."""
import numpy as np

from llw.ml import classes as C
from llw.ml.labels import load_label_cfg, map_worldcover, per_date_label, static_clean, worldcover_tiles


def test_classes_from_yaml():
    T = C.load_taxonomy()
    assert (C.W, C.WV, C.V, C.S, C.F, C.I) == (1, 2, 3, 4, 5, 6) and T.ignore_index == 0
    assert list(T.trained_v1) == ["W", "WV", "V", "S", "I"]


def test_worldcover_mapping():
    wc = np.array([10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100, 0], np.uint8)
    got = map_worldcover(wc)
    assert got.tolist() == [C.V, C.V, C.V, C.V, C.I, C.S, 0, C.W, C.WV, 0, 0, 0]


def test_worldcover_tiles():
    assert worldcover_tiles((78.33, 17.40, 78.42, 17.48)) == ["N15E078"]
    assert worldcover_tiles((77.93, 16.70, 78.03, 16.80)) == ["N15E075", "N15E078"]
    assert worldcover_tiles((78.80, 18.05, 78.90, 18.15)) == ["N18E078"]


def _refl(ndvi_like: str, n: int):
    sp = {"water": [0.06, 0.05, 0.04, 0.035, 0.03, 0.025, 0.02, 0.02, 0.01, 0.008],
          "veg": [0.04, 0.07, 0.05, 0.12, 0.25, 0.30, 0.35, 0.36, 0.22, 0.12],
          "bare": [0.10, 0.13, 0.17, 0.19, 0.21, 0.22, 0.23, 0.24, 0.32, 0.28],
          "wetveg": [0.04, 0.07, 0.04, 0.10, 0.20, 0.25, 0.30, 0.30, 0.09, 0.05]}[ndvi_like]
    return np.repeat(np.asarray(sp, np.float32)[:, None, None], n, axis=2)


def test_static_rules():
    cfg = load_label_cfg()["clean"]
    mapped = np.array([[C.W, C.W, C.V, C.V]], np.uint8)
    freq = np.array([[0.9, 0.1, 0.8, 0.0]], np.float32)
    ncl = np.array([[10, 10, 10, 2]])
    out, st = static_clean(mapped, freq, ncl, cfg)
    assert out.tolist() == [[C.W, 0, 0, 0]]
    assert st["R1_W_rarely_water_to_ignore"] == 1 and st["R2_land_persistently_water_to_ignore"] == 1
    assert st["R0_few_clear_obs_to_ignore"] == 1


def test_per_date_rules():
    cfg = load_label_cfg()["clean"]
    # pixels: W static but bare on date; cropland bare on date; cropland green; persistently-water wet veg; cloud
    static = np.array([[C.W, C.V, C.V, C.W, C.V]], np.uint8)
    wc = np.array([[80, 40, 40, 80, 40]], np.uint8)
    refl = np.concatenate([_refl("bare", 1), _refl("bare", 1), _refl("veg", 1), _refl("wetveg", 1), _refl("veg", 1)], 2)
    valid = np.array([[True, True, True, True, False]])
    freq = np.array([[0.2, 0.0, 0.0, 0.9, 0.0]], np.float32)
    lab, st = per_date_label(static, wc, refl[:, None, 0, :], valid, cfg, freq)
    # pixel 3 (W, wet veg on date) is first set to ignore by R3, then relabelled WV by R9
    assert lab.tolist() == [[0, C.S, C.V, C.WV, 0]]
    assert st["R3_W_dry_on_date_to_ignore"] == 2 and st["R5_crop_bare_on_date_to_S"] == 1
    assert st["R9_wet_vegetation_pseudo_WV"] == 1 and st["masked_cloud_nodata"] == 1
