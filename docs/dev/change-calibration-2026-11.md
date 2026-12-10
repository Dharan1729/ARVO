# Change-engine calibration sweep (2026-11-07)

> **Engine version note (2026-12-10).** The engine keys in this document (e.g. `ml-438b51b1`) were produced by
> `ENGINE_VERSION = "1"`. Version 2 changed how zones, severity, ranking, alert re-linking and summaries are
> computed (llw/change/README.md, "Engine versions"), so the same config now hashes to a different key
> (`config/change.yaml` in ml mode: `ml-2e33a6be`). The candidate-level detection (land state, flags, tracking,
> persistence) is unchanged, so the track counts here still hold; severity labels, zone counts and alert budgets
> do not, and the sweep should be re-read with that in mind.

**Status: label-free calibration.** Nothing here is accuracy. No human-verified change labels exist yet. Every metric below is an *operational proxy*, and the thresholds remain heuristics until the pilot labelling workflow (docs/08) produces precision@k.

## Setup
- **Cells:** 5 pilot cells, C01–C05, with 571 monitored assets.
- **Periods:** reference 2019–2022; monitoring 2023-01 → 2026-10 (46 months).
- **Run type:** each variant is a full shadow replay. Candidates are written under their own `engine_key`; no alerts are created.
- **Land-state source:**
  - `index` = MNDWI/NDVI/NDBI/BSI rules.
  - `ml` = UNet++ EfficientNet-B2 v1, with the index rules as fallback where a date has no ML product.

| Variant | Changes vs v0 defaults |
|---|---|
| v0 | k_obs 2, d_days 10, require_confirmed [WATER_LOSS], built_ref_freq_max 0.20, month_majority 0.50, ml_min_prob 0.40 |
| A | k_obs 3, d_days 30 |
| B | A + built_ref_freq_max 0.10, month_majority 0.60, ml_min_prob 0.55 |
| C | B + k_obs 4, d_days 60 |
| **D (adopted)** | B + require_confirmed [WATER_LOSS, **BUILT, FILL**]: the change must survive a monsoon |

## Results

The table counts **would-be alerts**: tracks that were ever planned as ALERTED, subject to the 25 per cell per month budget.

| Engine | Variant | Would-be alerts | Later reverted | Assets alerted | BUILT/FILL on TGRAC-2023 *Live* assets | BUILT/FILL on TGRAC-2023 *Built* assets | Median first-seen → alert (months) |
|---|---|---|---|---|---|---|---|
| index | v0 | 4105 | 71 % | 504 | 92 % | 95 % | 1.9 |
| index | A | 3610 | 69 % | 482 | 89 % | 94 % | 2.8 |
| index | B | 3156 | 72 % | 433 | 80 % | 84 % | 2.5 |
| index | C | 2590 | 68 % | 408 | 74 % | 82 % | 3.2 |
| index | D | 1272 | 58 % | 319 | 55 % | 70 % | 6.9 |
| ml | v0 | 3411 | 71 % | 493 | 91 % | 83 % | 1.3 |
| ml | A | 2754 | 67 % | 474 | 90 % | 82 % | 2.0 |
| ml | B | 2761 | 68 % | 449 | 81 % | 80 % | 1.9 |
| ml | C | 2183 | 64 % | 426 | 75 % | 78 % | 3.0 |
| **ml** | **D** | **1122** | **44 %** | 324 | 54 % | 61 % | 9.8 |

Assets with a TGRAC 2023 status: 203 Live and 146 Built (partially or totally).

## Reading the results
- **Persistence by obs count / span (A, C) barely helps.** Inspecting a reverted track showed why: a 2,000 m² patch was labelled built-up on 14 dry-season dates (Feb–Apr) and reverted in May. Dry bare soil looks like built-up, both spectrally and to the model, *for months*, so persistence within one season cannot separate it.
- **Requiring BUILT/FILL to persist across a monsoon (D) is the lever that works.** In ML mode it cuts would-be alerts by 67 % and the reverted share from 71 % to 44 %.
- **Cost of D: latency.** The median time from first detection to alert is about 9–10 months. This is a deliberate trade, precision over speed, and is mitigated by:
  1. provisional alerts for single-observation, high-severity BUILT/FILL inside the governing boundary (unchanged);
  2. PERSISTENT-but-unconfirmed candidates staying visible as a watchlist in the candidate table.
- **ML vs index under D:** ML has fewer alerts and fewer reverts.
- **TGRAC columns are a sanity signal only.** TGRAC statuses describe 2011→2023, *before* our monitoring window, so they cannot validate 2023–2026 detections. A Live→alert rate of 54 % says either many "Live" lakes see real edge change, or residual false positives remain. Only field/desk labels can say which.

## Remaining false-positive sources (hypotheses to test with labels)
- WATER_LOSS still reverts 67 % of the time even when confirmed, most likely because of inter-annual rainfall variability. It is the lowest-priority type (type_weight 0.5).
- `revert_k_persistent: 2` reopens long-confirmed tracks after two cloudy or flickering contradictions. Raising it for confirmed tracks is the next candidate change.
- ADJACENT_OUTER BUILT is about 30 % of alerts. This is real urban growth near lakes but not inside them; it is ranked Low and could move to a report-only tier.

Reproduce:

```
python -m llw.change.cli replay --mode ml --shadow --config config/change_variants/<V>.yaml
```

The comparison script was ad hoc; its queries are on `change_candidate.history`.
