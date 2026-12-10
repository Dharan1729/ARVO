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


ZONE_ORDER = ("INSIDE_GOVERNING", "BOUNDARY_UNCERTAIN", "INSIDE_BUFFER", "ADJACENT_OUTER")


def zone_label(areas: dict[str, float], min_area_m2: float = 0.0) -> str:
    """Primary zone = the zone holding the LARGEST share of the polygon; ties go to the legally more important
    zone (INSIDE_GOVERNING → BOUNDARY_UNCERTAIN → INSIDE_BUFFER → ADJACENT_OUTER); OUTSIDE when empty.

    Zones holding less than ``min_area_m2`` are ignored unless no zone reaches it (noise filter). The label says
    where most of the change is; how much lies inside the governing boundary is reported separately
    (:func:`inside_m2`) and drives severity through :func:`weighted_area`. (Before 2026-12 the first zone with
    ≥ 200 m² won, so a 5 ha polygon with 0.4 ha inside the lake was labelled "inside governing" — QA B2.)"""
    cand = {z: a for z, a in areas.items() if z in ZONE_ORDER and a > 0}
    if not cand:
        return "OUTSIDE"
    big = {z: a for z, a in cand.items() if a >= min_area_m2} or cand
    return max(big.items(), key=lambda kv: (kv[1], -ZONE_ORDER.index(kv[0])))[0]


def inside_m2(areas: dict[str, float]) -> float:
    """Area inside the governing boundary interior (excludes the ± uncertainty band)."""
    return float(areas.get("INSIDE_GOVERNING", 0.0))


def weighted_area(areas: dict[str, float], sc: dict) -> float:
    """Σ zone_weight × zone area: the protected-area equivalent of a polygon (inside counts fully, the outer ring
    at its weight). Used for severity and ranking so a mostly-outside polygon cannot outrank a smaller one that
    is wholly inside the lake."""
    zw = sc["zone_weight"]
    return float(sum(float(zw.get(z, 0.0)) * a for z, a in areas.items()))


def area_factor(area_m2: float, mmu_m2: float, sat_m2: float) -> float:
    if area_m2 <= mmu_m2:
        return 0.0
    return float(min(1.0, math.log(area_m2 / mmu_m2) / math.log(sat_m2 / mmu_m2)))


def persistence_factor(state: str, confirmed: bool) -> float:
    if confirmed:
        return 1.0
    return {"NEW": 0.0, "TRANSIENT": 0.0}.get(state, 0.5)


def severity(zone: str, change_type: str, area_m2: float, priority: int, state: str, confirmed: bool,
             sc: dict, mmu_m2: float, zone_areas: dict[str, float] | None = None) -> float:
    """severity = zone_w × type_w × (floor + (1−floor)·(0.5·area + 0.3·priority + 0.2·persistence)) ∈ [0,1].

    With ``zone_areas`` (the engine always passes them): zone_w is the area-weighted mean zone weight and the
    area factor uses :func:`weighted_area`, so only the part of the change inside the protected zones counts.
    Without them (legacy callers) the primary zone's weight and the whole area are used."""
    zw = float(sc["zone_weight"].get(zone, 0.0))
    if zone_areas:
        tot = sum(zone_areas.values())
        wa = weighted_area(zone_areas, sc)
        zw = wa / tot if tot > 0 else 0.0
        area_m2 = wa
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
