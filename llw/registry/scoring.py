"""Match scores and decision thresholds for source reconciliation.

All scores are in [0, 1]. Decision bands (fixed by the product spec):
``score ≥ ACCEPT`` → ACCEPTED (auto), ``score < REJECT`` → REJECTED (auto), otherwise PROPOSED
(human review).

Polygon ↔ polygon score (L34, BaseLayers L14, SOI L32, Satellite-2022 L31 against an asset)::

    score = Σ wᵢ·cᵢ / Σ wᵢ   over the components that are *available*
    c_iou   = min(1, IoU / IOU_REF)                    w = 0.45
    c_cont  = |A∩B| / min(|A|, |B|)   (containment)    w = 0.35
    c_name  = name_similarity(asset name, record name) w = 0.10   (only if both have a specific name)
    c_vill  = village_similarity (or vlgcd11 equality) w = 0.10   (only if both carry a village)

Calibration (statewide, all 37,892 L29 polygons; reproduce with ``python -m llw.registry.calibrate``):
* Official layers disagree on outlines. Median best-match IoU of L29 against L34 / BASE14 / SOI / L31 is
  0.40 / 0.54 / 0.36 / 0.58 counting L29 polygons with no overlap (= docs/02 §2.4), 0.49 / 0.62 / 0.52 /
  0.66 among overlapping ones. Even L29↔L34 pairs whose names agree (similarity ≥ 0.85, n = 7,109) have
  median IoU 0.53 and median containment 0.80. A raw "IoU ≥ 0.75" rule would auto-accept well under a
  third of true correspondences, so IoU is rescaled: IoU ≥ IOU_REF = 0.6 (≈ the median of name-agreeing
  and overlapping best pairs) counts as full geometric agreement.
* Containment rescues the frequent "one outline is a subset of the other" case (water spread vs full
  tank outline) but alone is weaker evidence than IoU (a small kunta can sit inside a large tank's
  outline), hence 0.35 < 0.45.
* Names are weak evidence: the same tank is often recorded under different local names ("Pedda Cheruvu"
  vs "Oora Cheruvu"); L29↔L34 pairs with dissimilar names (< 0.4, n = 578) still have median IoU 0.37.
  Names and village therefore get 0.10 each and are omitted (re-normalised) when absent, so a missing
  name never counts against a match.
* Resulting decision shares (accept / propose / reject) for *mutual-best* pairs:
  L34 58 / 35 / 6 %, BASE14 80 / 17 / 3 %, SOI 59 / 32 / 9 %, L31 83 / 15 / 3 %. Overlapping pairs that
  are best for neither side (slivers against a neighbour): 0 % accepted, 67–71 % rejected, rest proposed.
  L34 pairs with agreeing names: 65 / 32 / 3 %; with disagreeing names: 36 / 49 / 15 %. The proposed
  share is in the 25–40 % ambiguous band anticipated in docs/02 §2.4.

Point ↔ polygon score (Jal Dharohar census points)::

    c_dist = 1 inside the polygon, else 1 − d/POINT_MAX_DIST_M (0 beyond 30 m)   w = 0.6
    c_vill = 1 if census village_code == asset vlgcd11, else village-name similarity w = 0.4

HMDA lake list (no geometry) — name and village only::

    score = 0.6·name_similarity + 0.4·village_similarity
    ACCEPTED only if name ≥ HMDA_ACCEPT_NAME and village ≥ HMDA_ACCEPT_VILLAGE and the pair is the
    unique best in both directions; otherwise PROPOSED (never auto-accepted on weak evidence);
    candidates need name ≥ HMDA_MIN_NAME and village ≥ HMDA_MIN_VILLAGE.
"""
from __future__ import annotations

ACCEPT = 0.75
REJECT = 0.30

IOU_REF = 0.6
W_IOU, W_CONT, W_NAME, W_VILLAGE = 0.45, 0.35, 0.10, 0.10

POINT_MAX_DIST_M = 30.0
W_DIST, W_PT_VILLAGE = 0.6, 0.4

W_HMDA_NAME, W_HMDA_VILLAGE = 0.6, 0.4
HMDA_ACCEPT_NAME, HMDA_ACCEPT_VILLAGE = 0.9, 0.85
HMDA_MIN_NAME, HMDA_MIN_VILLAGE = 0.6, 0.8

DUPLICATE_IOU = 0.95   # two records of the same seed source this similar are the same feature


def _weighted(parts: list[tuple[float, float | None]]) -> float:
    num = sum(w * c for w, c in parts if c is not None)
    den = sum(w for w, c in parts if c is not None)
    return round(num / den, 4) if den else 0.0


def polygon_score(iou: float, containment: float, name_sim: float | None = None,
                  village_sim: float | None = None) -> float:
    """Weighted polygon match score; name/village are skipped (re-normalised) when None."""
    if not (0 <= iou <= 1 and 0 <= containment <= 1):
        raise ValueError(f"iou/containment out of range: {iou}, {containment}")
    return _weighted([(W_IOU, min(1.0, iou / IOU_REF)), (W_CONT, containment),
                      (W_NAME, name_sim), (W_VILLAGE, village_sim)])


def point_score(distance_m: float, village_sim: float | None = None) -> float:
    """Score of a census point at ``distance_m`` from the asset polygon (0 = inside)."""
    if distance_m < 0:
        raise ValueError("distance must be >= 0")
    c_dist = max(0.0, 1.0 - distance_m / POINT_MAX_DIST_M)
    return _weighted([(W_DIST, c_dist), (W_PT_VILLAGE, village_sim)])


def hmda_score(name_sim: float, village_sim: float) -> float:
    return round(W_HMDA_NAME * name_sim + W_HMDA_VILLAGE * village_sim, 4)


def decide(score: float) -> str:
    """Decision band of a score."""
    if score >= ACCEPT:
        return "ACCEPTED"
    if score < REJECT:
        return "REJECTED"
    return "PROPOSED"
