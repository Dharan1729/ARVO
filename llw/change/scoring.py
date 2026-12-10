"""Zone classification, severity and confidence (FR-C4, FR-C7). All weights live in config `scoring`;
they are documented heuristics to be calibrated in the pilot — not measured quantities."""
from __future__ import annotations

import math

import numpy as np

from llw.change.io import Z_BAND, Z_BUF, Z_GOV, Z_OUTER, ZONE_NAME

PIXEL_M2 = 100.0


def zone_areas(zone_codes: np.ndarray, px_m2: float = PIXEL_M2) -> dict[str, float]:
    cnt = np.bincount(zone_codes.astype(np.int64), minlength=5)
    return {ZONE_NAME[z]: float(cnt[z] * px_m2) for z in (Z_GOV, Z_BAND, Z_BUF, Z_OUTER) if cnt[z]}


def zone_label(areas: dict[str, float], min_area_m2: float) -> str:
    """First zone (by legal importance) holding ≥ min_area_m2; else the largest zone; else OUTSIDE.

    Order: INSIDE_GOVERNING (interior, outside the uncertainty band) → BOUNDARY_UNCERTAIN → INSIDE_BUFFER →
    ADJACENT_OUTER. A polygon that only touches the governing interior with a sliver therefore does not get
    'inside' status; one mostly in the ±band is reported as boundary-uncertain."""
    for z in ("INSIDE_GOVERNING", "BOUNDARY_UNCERTAIN", "INSIDE_BUFFER", "ADJACENT_OUTER"):
        if areas.get(z, 0.0) >= min_area_m2:
            return z
    if areas:
        return max(areas.items(), key=lambda kv: kv[1])[0]
    return "OUTSIDE"


def area_factor(area_m2: float, mmu_m2: float, sat_m2: float) -> float:
    if area_m2 <= mmu_m2:
        return 0.0
    return float(min(1.0, math.log(area_m2 / mmu_m2) / math.log(sat_m2 / mmu_m2)))


def persistence_factor(state: str, confirmed: bool) -> float:
    if confirmed:
        return 1.0
    return {"NEW": 0.0, "TRANSIENT": 0.0}.get(state, 0.5)


def severity(zone: str, change_type: str, area_m2: float, priority: int, state: str, confirmed: bool,
             sc: dict, mmu_m2: float) -> float:
    """severity = zone_w × type_w × (floor + (1−floor)·(0.5·area + 0.3·priority + 0.2·persistence)) ∈ [0,1]."""
    zw = float(sc["zone_weight"].get(zone, 0.0))
    tw = float(sc["type_weight"].get(change_type, 0.5))
    levels = int(sc["priority_levels"])
    pf = float(np.clip((levels - int(priority or levels)) / max(levels - 1, 1), 0, 1))   # 1 → 1.0, 5 → 0.0
    af = area_factor(area_m2, mmu_m2, float(sc["area_saturation_m2"]))
    fl = float(sc["modifier_floor"])
    mod = fl + (1 - fl) * (0.5 * af + 0.3 * pf + 0.2 * persistence_factor(state, confirmed))
    return round(zw * tw * mod, 4)


def severity_label(s: float, sc: dict) -> str:
    if s >= sc["severity_high"]:
        return "High"
    if s >= sc["severity_medium"]:
        return "Medium"
    return "Low"


def confidence(signal: float, n_sup: int, n_con: int, quality: float, traj_frac: float, boost: float) -> float:
    """confidence = signal (model prob / index margin) × persistence × observation quality × trajectory boost.

    persistence = (1 − 0.5^n_sup) · n_sup/(n_sup + n_con): 1 obs → 0.5, 2 → 0.75, 3 → 0.875, discounted
    by contradicting observations."""
    if n_sup <= 0:
        return 0.0
    pers = (1 - 0.5 ** n_sup) * n_sup / (n_sup + n_con)
    c = signal * pers * quality * (1 + boost * traj_frac)
    return round(float(min(1.0, max(0.0, c))), 4)
