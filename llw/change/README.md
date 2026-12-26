# llw.change: temporal change detection and alert generation (Tier A)

This package implements docs/04 §4.9 (temporal pipeline) and §4.10 (alert generation), FR-C1..FR-C10 and the docs/03 §10
evidence package. It works in two land-state modes, chosen in config (`mode`) or with `--mode`:

* `index`: transparent spectral rules on the S2 ARD. It runs before any ML product exists and is the honest
  baseline the ML model is compared against.
* `ml`: argmax and max-probability of `data/products/{cell}/s2/{date}_landstate.tif` / `_prob.tif`. Dates
  without a product fall back to the index rules, and the fallback is counted.

**Every threshold is a heuristic default and has to be calibrated in the pilot.** The values come from the
literature or first principles. None of them was measured on Telangana labels yet.

## Running

```bash
.venv/bin/python -m llw.change.cli status                                   # inputs / cache / baselines per cell
.venv/bin/python -m llw.change.cli baseline    --cells C01,C02 --mode index  # cache + baseline + observation rows
.venv/bin/python -m llw.change.cli replay      --mode index --from 2023-01 --to 2026-10   # all cells, monthly replay
.venv/bin/python -m llw.change.cli close-month --month 2026-11 --mode index  # resumes from the 2026-10 snapshot
.venv/bin/python -m llw.change.cli evidence    --mode index [--force]        # chips + time series for alerts
.venv/bin/python -m llw.change.cli replay      --mode ml --shadow ...         # ML candidates only, for comparison
.venv/bin/python -m llw.change.evaluate report                               # → data/eval/change_report.md
.venv/bin/python -m llw.change.evaluate export-labels / import-labels <gpkg>
```

* Apply `db/migrations/005_change.sql` first.
* Cells run in parallel: one spawned process per cell, `run.max_workers` = 3 by default. A real pilot cell
  (113 assets, AOI 150 k px, 47 dates) peaked at about 0.6 GB.
* `replay` runs the baseline step automatically when the cache is stale (new ARD dates or changed assets).
* Every command records a `pipeline_run` with per-cell stats: kind BASELINE / CHANGE / MONTHLY_CLOSE / EVIDENCE.

## Modules

| file | role |
|---|---|
| `io.py` | Loads current assets (`valid_to IS NULL`, current boundaries) and records partial cell coverage. Loads assets (DB, or the registry gpkg as fallback) and rasterises zones to the cell grid. Builds the compact per-cell cache. |
| `landstate.py` | Index rules, the bright/dry (fill) signature, ML conversion, S1 Otsu water, decision-level fusion. |
| `baseline.py` | Seasonal envelope, max extent, frozen reference state, harmonic breaks. Writes files and `baseline` rows. |
| `trajectory.py` | Vectorised CCDC-lite harmonic regression and break scan. |
| `detect.py` | Monthly flags, components, tracking, the persistence state machine, scoring calls. |
| `scoring.py` | Zone label, severity, confidence. |
| `alerts.py` | Alert planning (pure), plus `change_candidate` / `alert` / `alert_candidate` / `asset_month_status` writes and re-run cleanup. |
| `observe.py` | Per-asset, per-date `observation` rows (dashboard time series). |
| `evidence.py` | Before/after chips, SWIR and class chips, the water time-series PNG, and `evidence_item` rows. |
| `pipeline.py`, `cli.py` | Per-cell orchestration and the CLI. |
| `evaluate.py` | TGRAC consistency, labelling export/import, operational stats, the report. |
| `synthetic.py` | Scripted synthetic ARD scenarios used by the tests. |

## Algorithm

**1. Inputs and memory.** The engine keeps only pixels inside some asset's AOI, the "packed AOI": governing ∪ buffer ∪ a
0–100 m outer ring. That is about 17 % of a cell. Each ARD date is read once (7 of the 11 bands) and reduced to
T×N on-disk `.npy` memmaps under `data/baselines/_cache/{cell}/`:

* int8 MNDWI, NDVI, NDBI, BSI (scaled ×100);
* uint8 flags: valid, bright, SCL-water;
* uint8 state and confidence for each mode;
* int16 S1 VV and VH;
* uint8 S1 water code.

The cache is keyed by a hash of the AOI and the land-state config, and new dates are appended incrementally.

**2. Zones (FR-C4).** For each asset the engine rasterises:

* the governing geometry;
* a ±`boundary_uncertainty_px` band around the governing edge (default 1 px). The band widens to
  `ceil(positional_accuracy_m / 10)` when the registry provides that, because official boundaries agree only at
  IoU 0.4–0.6 (docs/02 §2.4);
* the buffer ring: `BUFFER_NOTIFIED`, else `BUFFER_DERIVED`, else a 30 m engine-derived buffer that is logged;
* the outer ring (100 m).

Pixel ownership goes to the best zone rank (interior < band < buffer < outer). On a tie the smaller asset wins,
because tanks in a cascade overlap.

A polygon's **primary zone is the zone holding the largest share of its area** (zones under 200 m² are ignored
unless nothing reaches 200 m²; ties go to the legally more important zone: INSIDE_GOVERNING (interior only) →
BOUNDARY_UNCERTAIN → INSIDE_BUFFER → ADJACENT_OUTER). Area per zone is stored in `zone_areas`, and the area inside
the governing interior separately in `alert.inside_m2`. (Until 2026-12 the first zone with ≥ 200 m² won, so a
5 ha polygon with 0.4 ha inside the lake was labelled "inside governing"; QA B2.)

**3. Land state per date.**

Index rules, applied in order:

1. W: MNDWI > 0 and NDVI < 0.2 (or SCL = water and MNDWI > −0.15).
2. V: NDVI ≥ 0.35.
3. I: NDVI < 0.25, NDBI > −0.1, BSI < 0.08 and MNDWI < −0.05.
4. S: everything else.
5. WV: a V pixel that was W in ≥ 30 % of reference observations and is still moist (MNDWI > −0.3).

Index confidence is 0.5 + 0.5·tanh(margin / 0.1).

The **bright/dry signature** (NDVI < 0.15, BSI > 0.05, SWIR1 > 0.28, MNDWI < −0.25) is computed from the ARD in both
modes. Class F is never predicted for a single date; fill is detected as a transition (see FILL below).

**S1:** a pixel is water when VV < a threshold. The threshold is fitted by Otsu inside each asset's AOI per date.
Otsu is trusted only when η ≥ 0.75 *and* the two class means are ≥ 6 dB apart (a single Gaussian already gives
η ≈ 0.64), and the result is clamped to [−24, −14] dB. Otherwise the default −18 dB is used.

* "Not water" with VH > −18 dB over a historically wet pixel is treated as an aquatic-vegetation hint. It never
  counts as dry-bed evidence.
* Fusion happens at the decision level: S2 where it is valid, otherwise S1 for water / not-water only.

**4. Baseline.** The reference period is 2019-01-01..2022-12-31. If it has fewer than 30 S2 dates, the earliest 3 years
of data are used instead. Per pixel the baseline holds:

* class counts by calendar month, and S1 water / valid counts by month;
* wet frequency by month = (W + WV + S1 water) / valid. Months with fewer than 2 observations are pooled with
  m±1, and `hist_ok` marks months with enough history;
* the max-extent mask: wet in ≥ 30 % of observations in some month;
* bright frequency by month and built frequency;
* the modal state per month and overall. This is the **reference state frozen at monitoring start**. It is not
  rolling, so slow creep is never absorbed into "normal";
* the shoreline band (±1 px of the max extent);
* harmonic breaks.

Monitoring starts the day after the reference period ends.

**5. Per-observation change flags.** These are checked for every S2 date in month M:

* **FILL**: bright signature, rare for this calendar month in the reference (< 20 %, so a naturally bright dry bed
  is seasonal), on a max-extent or historically W/WV/V pixel, and now S/F/I. This is the F transition.
* **BUILT**: now I on a pixel built in < 10 % of reference observations.
* **AGRI_INGRESS**: now V on a pixel *historically wet this calendar month*. Dry-season cultivation of a normally
  dry bed is therefore never flagged, which matches the TGRAC finding that agricultural statuses reverse
  (docs/02 §2.3a).
* **WATER_LOSS**: now S on a max-extent pixel historically wet this month. This is dryness outside the seasonal
  envelope (FR-C5). S1 "not water" also supports it when S2 is blind.

**6. Monthly decision.**

* A pixel is flagged when it is flagged in ≥ 60 % of its valid S2 observations that month (S1 decides only where S2
  saw nothing). Its type is the most-supported type.
* Pixels in the shoreline band need ≥ 2 supporting observations.
* **Drought guard:** if ≥ 80 % of an asset's expected-wet area is dry, the drying is basin-wide. WATER_LOSS and
  AGRI flags are suppressed as SEASONAL and logged (`seasonal_basin_dry`).
* Max-extent area that is dry but expected to be dry is logged as `seasonal_dry_m2`. These are the explicit
  "seasonal drawdown, no alert" records.
* Then: binary closing (connectivity only, area counts original pixels), 8-connected components split by owning
  asset, and a **minimum mapping unit of 5 px = 500 m²**.

**7. Tracking (FR-C8).**

* A component updates an open track of the same asset (or one that became TRANSIENT within the last 90 days) if
  IoU > 0.3 **or** ≥ 50 % of the smaller footprint lies inside the larger one. The containment rule is there for
  growing changes.
* The footprint is cumulative.
* The per-date evidence on a track's pixels:
  * a date **supports** if ≥ 50 % of its valid pixels are flagged and **contradicts** if ≤ 20 % are;
  * a date counts only if ≥ 50 % of the track's pixels are valid;
  * on water-origin tracks, S1 water contradicts, and S1 "not water" in a wet-season month supports.

**8. State machine** (`change_candidate.state`):

* NEW → PERSISTENT at ≥ k = 3 supporting observations spanning ≥ d = 30 days (FR-C6). PERSISTENT → ALERTED at
  month close.
* NEW followed by one contradiction, or PERSISTENT/ALERTED followed by 2 consecutive contradictions, becomes
  TRANSIENT. A NEW track with no support for 120 days also becomes TRANSIENT.
* `confirmed` (confirmed-persistent) means the change survived a wet season. Either it is still changed in a
  wet-season month (Jul–Oct) in which the rest of the asset refilled (≥ 50 % of its expected-wet area wet), or it
  is supported both before and after a wet-season window.

**9. Trajectory (CCDC-lite).**

* Per pixel and per index (MNDWI, NDVI, NDBI): weighted least squares of a0 + annual + semi-annual harmonics,
  fitted on reference clear observations, with RMSE floored at 0.05.
* A break is k = 3 consecutive same-sign residuals greater than 3·RMSE in the monitoring period.
* This only *corroborates* candidates: confidence ×(1 + 0.25·share of pixels with a confirmed break). It never
  creates an alert on its own.

**10. Scoring (FR-C7).** These are heuristics.

* severity = zone_w × type_w × (0.6 + 0.4·(0.5·area_f + 0.3·priority_f + 0.2·persistence_f))
  * zone weights: GOV 1.0, BAND 0.7, BUFFER 0.8, OUTER 0.4. **Only the area inside the protected zones counts:**
    weighted area = Σ zone weight × zone area; zone_w = weighted area / total area (the area-weighted mean
    weight), and area_f uses the weighted area. A change entirely inside the governing interior scores exactly
    as before; one that is mostly in the outer ring scores much lower.
  * type_w: BUILT 1.0, FILL 0.9, AGRI 0.6, WATER_LOSS 0.5.
  * area_f = log(area / 500 m²) / log(10 000 / 500), clipped to 0..1.
  * priority_f: priority 1 → 1, priority 5 → 0.
  * persistence_f: NEW 0, PERSISTENT 0.5, confirmed 1.
  * Labels: High ≥ 0.6, Medium ≥ 0.35, otherwise Low. Example: built inside the governing geometry, 600 m²,
    persistent, priority 3 → 0.70, High (consistent with docs/03 §10).
* confidence = signal (mean model probability or index margin over supporting pixels) × persistence
  (1 − 0.5^n_sup)·n_sup / (n_sup + n_con) × observation quality (mean valid share) × trajectory boost.

**11. Alerts (month close).** A track becomes an alert when all of these hold:

* it is PERSISTENT;
* its zone is not OUTSIDE;
* confidence ≥ 0.3 and the seasonal test is PASS;
* WATER_LOSS tracks are confirmed;
* AGRI tracks have wet-season support.

On top of that:

* **Provisional alerts:** a single-observation BUILT/FILL inside the governing geometry with severity ≥ 0.75.
* **Budget:** top 25 new alerts per cell per month by severity × confidence, then by area inside the governing
  boundary (FR-C10, applied per cell in the pilot). The rest stay candidates and compete again next month.
* **One alert follows one track** (`alert.track_key`). An alerted track that grows or changes **updates its own**
  alert. `governing_boundary_id` and `monitoring_month` stay frozen; `first_seen` can only move earlier. A
  different track overlapping the same place gets its own alert. (Before 2026-12 a new track could take over any
  open overlapping alert, so tracks overwrote each other's geometry and summary; QA M9.)
* **Resolved alerts are frozen** (DISMISSED, CLOSED, NO_ENCROACHMENT, AUTHORISED_WORK, MERGED): geometry,
  scores and summary stay what was reviewed. If the track then grows ≥ 1.5× and by ≥ 500 m², it is detached and
  competes for a new alert the next month.
* The alert keeps the cumulative footprint (`area_m2`, every pixel ever matched) and the latest month's extent
  (`current_area_m2`); the summary mentions the latest extent when it is below 80 % of the footprint.
* Alert code: `ALR-{YYYY-MM}-{cell}-{nnnn}`.
* The summary is plain language and leads with the inside area, e.g. "~2,500 m² of earth fill / disturbed ground:
  1,500 m² (60%) inside the mapped waterbody boundary, 1,000 m² within 100 m outside the buffer; mostly inside the
  mapped waterbody boundary. First seen 2024-02-06, persisted in 3 observations; still present after a wet-season
  refill. Reference state W → now F. Not a legal determination."
* An alerted track that later reverts sets `candidate_state = TRANSIENT` on **its own** alert and the summary says
  "REVERTED in YYYY-MM … treat as a likely false or temporary change" instead of "still present". This is the FP
  proxy; the alert status itself belongs to the API, which ranks reverted alerts last and counts them separately.
* ML runs record the segmentation model on the CHANGE `pipeline_run` (`model_version_id`, and
  `params.model_version_ids` when several were used).

**12. FR-C9.** `asset_month_status` gets one row per monitored asset × month:

* `OBSERVED`: ≥ 1 S2 date with ≥ 90 % of the governing geometry clear (`settings.min_valid_fraction`).
* `PARTIAL`: an S2 date with 25–90 % of the governing geometry clear.
* `S1_ONLY`.
* `NO_OBSERVATION`.

**13. Evidence.**

* The "after" image is the supporting S2 date with the best asset valid fraction, preferably within the alert
  month.
* The "before" image is a reference-period S2 date within ±1 calendar month of the "after" image (same season).
* Chips: true colour with a 2–98 % stretch shared by the two dates, SWIR false colour, and land-state classes in the
  classes.yaml colours. Overlays: governing boundary in yellow, buffer dashed cyan, change polygon in magenta.
* A 36-month water-area time series shows S2 and S1, the reference envelope, grey shading for months with no
  observation, light-blue shading for S1-only months, and the first-seen date.
* Files go to `data/evidence/{alert_code}/`. `evidence_item` rows store the sha256 and a uri relative to `data_dir`.

## Engine versions

`ENGINE_VERSION` (llw/change/config.py) is part of the `engine_key` hash, so a semantic change without a config
change still yields a new key and leaves earlier candidates intact for comparison.

| version | date | key (config/change.yaml, ml) | change |
|---|---|---|---|
| 1 | 2026-11 | `ml-438b51b1` | calibration sweep (docs/dev/change-calibration-2026-11.md) |
| 2 | 2026-12 | `ml-2e33a6be` | zone by largest area share; severity and ranking on the zone-weighted (inside) area; `inside_m2` / `current_area_m2`; one alert per track (no re-link of untouched alerts, `first_seen` only moves earlier); resolved alerts frozen; reverted alerts get a REVERTED summary; a provisional alert stays provisional if its track reverts before confirmation, and `was_provisional` records that it was raised provisionally. Tracking, land state and persistence are unchanged: re-running the pilot replay under v2 (2026-12-10) reproduced all 1,344 alert codes with identical track, area, zone, severity, candidate state, first_seen and status (only `alert_id`, `engine_key` and the provisional flags changed). |

## Idempotency and versioning

* `engine_key` = `{mode}-{sha8(config + engine version)}`. Candidates are versioned by engine key: index and ML
  runs coexist in `change_candidate` and are compared in the evaluation report.
* A re-run replaces candidates by (engine_key, track_key). It does that by deleting rows created after the resume
  point and upserting the rest.
* **Alerts form one published set per cell.** A publishing re-run of months ≥ F deletes the *untouched* alerts of
  that cell. Untouched means status NEW with no transition, review, inspection or referral. Each deletion is
  written to `audit_event` as `DELETE_RERUN`. The re-run then re-creates them with the same deterministic codes.
* Alerts a human has touched are never deleted (an alert that another alert was merged into also counts as
  touched). If the re-run produces the same change (same track_key, or the same asset with IoU > 0.3 against a
  touched alert whose own track is not live in this run), it re-links the candidate to the existing alert instead
  of creating a duplicate. Untouched alerts are never re-linked.
* `--shadow` writes candidates only.
* Tracker snapshots for each month are stored under `data/baselines/{cell}/{engine_key}/tracker/` so that
  `close-month` resumes without a full replay. A snapshot is invalidated when the baseline or AOI hash changes.

## Outputs

* `data/baselines/_cache/{cell}/`: the compact stacks, plus meta.json.
* `data/baselines/{cell}/{engine_key}/`:
  * `baseline.npz`;
  * `wet_freq_month.tif` (12 bands, ×200, 255 = nodata);
  * `max_extent.tif`;
  * `reference_state.tif` (modal state overall and per month);
  * `assets/{asset_code}.json` with the reference class fractions and the monthly wet-fraction envelope;
  * `meta.json`;
  * `replay_*.json` with per-month stats;
  * `tracker/`.
* DB tables: `observation`, `baseline`, `change_candidate`, `alert`, `alert_candidate`, `evidence_item`,
  `asset_month_status`.

## Limitations (state them honestly)

* **Index-mode I vs S separation is weak.** Concrete and dry soil overlap in NDBI and BSI. This is the main reason
  for ML mode. Persistence through the monsoon helps, because bare soil greens up and built surfaces do not.
* **Paddy inside a tank bed in the wet season** can look moist (WV) in index mode, so AGRI_INGRESS recall there is
  limited.
* **10 m cannot see single structures** (docs/05 §5.2). BUILT means a built-up *patch* of at least about 500 m².
* The **Jul–Sep S2 blindness** (docs/02 §2.6) means monsoon detection relies on S1 water / not-water only.
* **S1 Otsu often falls back** to the −18 dB default. On the real C01 cell, 8 of 565 asset-dates were bimodal,
  because small tanks rarely give a bimodal VV histogram.
* **The 2022 Earth Search mirror gap** (6 dates) thins the reference period. Months with thin history are pooled
  (m±1) and flagged in `hist_ok`.
* **Zone decisions near edges** depend on boundary quality. The uncertainty band only reflects it; it cannot fix it.
* The **drought guard** can mask real water-spread loss in a drought year. Such loss is caught after the next refill
  (confirmed-persistent).
* **Budget, severity and confidence** are uncalibrated. Confidence is not a probability until it is calibrated
  against labels (reliability diagram, docs/05 §5.8).
* **Assets crossing a cell edge** (46 pilot assets) are clipped to their registry cell's grid. Their in-grid share
  is recorded as `asset_coverage` on alerts, month status, observations and baseline stats, and the alert summary
  says so. The outside part is *not analysed*; it is not reported as "unobserved" or "no change".
