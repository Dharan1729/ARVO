"""CLI helpers: stats must be JSONB-safe (regression: NaN in stats of a 0-task run crashed finish_run)."""
import json
import math

import numpy as np

from llw.imagery.cli import _json_safe, parse_months


def test_json_safe_replaces_nan_and_numpy():
    st = {"a": float("nan"), "b": np.float64(2.5), "q": {0.5: float("inf")}, "l": [np.nan, 1]}
    out = _json_safe(st)
    s = json.dumps(out, allow_nan=False)          # would raise on NaN/inf
    assert json.loads(s) == {"a": None, "b": 2.5, "q": {"0.5": None}, "l": [None, 1]}
    assert not any(isinstance(v, float) and math.isnan(v) for v in out.values() if v is not None)


def test_parse_months():
    assert parse_months("6-11") == {6, 7, 8, 9, 10, 11}
    assert parse_months("1,3,5-6") == {1, 3, 5, 6}
    assert parse_months(None) is None
