# Evaluation results

_Last run 2026-12-10 on an Apple M4 (MPS). All raw outputs are in `data/eval/` (gitignored). The small CSVs next
to this file are copies of the tables below._

**There is no ground truth yet.** Nobody has verified a pixel or an alert by hand. Every number on this page has
one of three labels:

| label | meaning |
|---|---|
| **[weak-label agreement]** | Agreement with ESA WorldCover maps that were spectrally cleaned. WorldCover is about 77 % accurate globally, and our cleaning rules use the same indices as the index baseline. Treat these as consistency checks, not accuracy. |
| **[operational proxy]** | Behaviour of the change engine with no reference at all: alert rates, reverts, latency, and agreement between engines. These measure stability and volume, not correctness. |
| **[ground truth]** | Human-verified labels. **None exist yet.** §5 ships the kit to produce them. |

## Headline numbers

| eval | result | class |
|---|---|---|
| Leave-one-cell-out CV, UNet++ EffNet-B2, 10-epoch recipe | mIoU **0.670 ± 0.022** over 5 folds (urban 0.669, peri-urban 0.680, rural 0.661); tuned index baseline 0.500 ± 0.045. The model wins every fold by 0.12–0.25. | weak-label agreement |
| Temporal hold-out (v1 trained on 2021) | Test cell C01: mIoU 0.669 (2021), 0.660 (2019), 0.664 (2023), 0.612 (2025). The 5-cell mean falls from 0.750 (2021) to 0.687 (2025). | weak-label agreement |
| Calibration of v1 probabilities, test cell C01 2021 | ECE 0.039. The model is over-confident by 5–9 points at 0.6–0.95 confidence. Temperature scaling fitted on the val cell does **not** fix it (T = 0.91, ECE 0.047). | weak-label agreement |
| Alert volume, published engine (ml, variant D) | 5.1 alerts per 100 assets per month: urban 5.7, peri-urban 5.6, rural 4.3 | operational proxy |
| Revert rate (alerts whose change later disappeared) | 53 % overall; 60 % for alerts with at least 12 months of follow-up; index engine 71 % / 83 % | operational proxy |
| `revert_k_persistent` 2 → 3 (shadow replay) | +6.7 % alerts, revert rate −1.3 pp, **+29 reverted alerts in absolute terms**. Not recommended without labels. | operational proxy |
| Latency from first detection to alert | median 239 days (IQR 82–357). BUILT/FILL median about 330 days because of the monsoon-confirmation rule. | operational proxy |
| ML vs index engine | 81 % of ML alerts overlap an index alert; asset-level Jaccard 0.70; matched pairs agree on change type 66 % of the time | operational proxy |
| Alert precision, precision@k, false alerts per 100 assets per month | **not measured**. The labelling kit (250-alert stratified sheet, guide, scorer) is ready; the scorer has only been tested on synthetic labels. | ground truth (none yet) |

---

## 1. Land-state segmentation: leave-one-cell-out CV  [weak-label agreement]

**Method.**
- Each of the 5 pilot cells is held out once as the test cell. One other cell is the validation cell, used for
  model selection and early stopping, and the remaining 3 train the model.
- The C01 fold uses exactly the v1 split (train C02, C03, C05; val C04).
- Training uses the default config `unetpp_effb2_s2` with one change: **10 epochs instead of 25** (still 150 steps ×
  batch 16 per epoch, cosine schedule compressed to 10 epochs). This was needed to fit 5 folds into the compute
  budget. Everything else is identical: same seed, loss, sampler, augmentation and bands.
- Evaluation is full-raster sliding-window over every 2021 date with ≥ 30 % valid pixels, as in v1.
- The tuned index baseline is re-tuned on each fold's training cells and scored on the same pixels.
- Two post-training steps were skipped because CV does not need them: the in-sample evaluation and the ONNX
  export. No model was registered in the DB. Script: `llw/eval/loco.py`.

**Fairness check.** The C01 fold trained with the 10-epoch recipe scores 0.669 test mIoU, the same as v1 trained
for 25 epochs (0.669). The shorter recipe does not handicap the folds.

Test-cell IoU per fold (UNet++ EffNet-B2, 10 epochs):

| test cell (stratum) | val | best epoch | W | WV | V | S | I | **mIoU** | mIoU without WV | tuned baseline mIoU |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 (urban) | C04 | 9 | 0.691 | 0.597 | 0.783 | 0.477 | 0.796 | **0.669** | 0.687 | 0.424 |
| C02 (peri-urban) | C05 | 7 | 0.873 | 0.511 | 0.830 | 0.528 | 0.782 | **0.705** | 0.753 | 0.496 |
| C03 (peri-urban) | C04 | 10 | 0.940 | 0.211 | 0.915 | 0.629 | 0.582 | **0.655** | 0.767 | 0.535 |
| C04 (rural) | C02 | 7 | 0.878 | 0.108 | 0.936 | 0.669 | 0.781 | **0.675** | 0.816 | 0.526 |
| C05 (rural) | C03 | 10 | 0.951 | 0.050 | 0.924 | 0.636 | 0.674 | **0.647** | 0.796 | 0.520 |
| **mean ± std** | | | 0.867 ± 0.104 | 0.295 ± 0.245 | 0.878 ± 0.068 | 0.588 ± 0.082 | 0.723 ± 0.093 | **0.670 ± 0.022** | 0.764 ± 0.050 | 0.500 ± 0.045 |
| literature-threshold baseline | | | 0.646 | 0.009 | 0.719 | 0.323 | 0.224 | 0.384 ± 0.038 | 0.478 | |

By stratum, mean mIoU:

| stratum | model | tuned baseline |
|---|---|---|
| urban (n = 1) | 0.669 | 0.424 |
| peri-urban (n = 2) | 0.680 | 0.516 |
| rural (n = 2) | 0.661 | 0.523 |

The model beats the tuned baseline on every fold, by +0.17 ± 0.06 mIoU (range +0.12 to +0.25). The largest gap
is on the urban cell.

By season, monsoon (Jun–Sep) is the weakest season on every fold. Mean mIoU over the 5 folds:

| season | mean mIoU |
|---|---|
| dry Jan–May | 0.687 |
| monsoon Jun–Sep | 0.616 |
| post-monsoon Oct–Dec | 0.631 |

Full per-fold tables are in `loco_folds.csv`.

**Reading.**
- v1's single-split test number (0.669) sits at the LOCO mean, so it was not a lucky split.
- The ±0.02 spread of mIoU hides much larger per-class variance:
  - **WV** (a spectral pseudo-label) ranges from 0.05 to 0.60 and is the most unstable class. On the rural cells
    WV has very few pixels.
  - **I** (built-up), which feeds BUILT alerts, ranges from 0.58 (C03) to 0.80.
  - **S** (bare soil) is the weakest stable class, at 0.48–0.67.
- Without WV, the mean mIoU is 0.764 ± 0.050.
- The strata cannot be compared statistically with n = 1–2 cells each.

## 2. Temporal hold-out: v1 (trained on 2021) on 2019–2026  [weak-label agreement]

**Method.**
- v1 products already exist for every date from 2019 to 2026. For each year Y, weak labels were rebuilt with the
  same code as `llw.ml.labels`:
  - the WorldCover-2021 map;
  - the static cleaning rules and per-date rules R0–R10, using **year Y's own** S2 water frequency.
- The products were then scored against these labels.
- As a sanity check, labels rebuilt for 2021 are pixel-identical to the training labels, and C01 2021 reproduces
  v1's reported test mIoU of 0.669.
- The tuned index baseline is scored on the same pixels as a control. Script: `llw/eval/temporal.py`.

**What this measures, and its confound.** The reference map is frozen at 2021. Real land change after (or before)
2021, such as urban growth, filled tanks or new water, counts as model error. The labels therefore get staler
with distance from 2021, and the drop below is an **upper bound** on model degradation.

Other notes:
- C02, C03 and C05 were training cells, so their 2021 dates are in-sample; their Δ also includes the in-sample
  bonus.
- **C01 (test) and C04 (val) are the clean read.**

mIoU of v1 by year (WorldCover-2021-based labels):

| cell (role) | 2019 | 2020 | **2021** | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|
| C01 (test, urban) | 0.660 | 0.663 | **0.669** | 0.670 | 0.664 | 0.633 | 0.612 | 0.603 |
| C04 (val, rural) | 0.634 | 0.602 | **0.718** | 0.736 | 0.712 | 0.731 | 0.721 | 0.687 |
| C02 (train) | 0.767 | 0.780 | 0.794 | 0.789 | 0.757 | 0.739 | 0.709 | 0.722 |
| C03 (train) | 0.781 | 0.677 | 0.770 | 0.711 | 0.687 | 0.709 | 0.689 | 0.677 |
| C05 (train) | 0.805 | 0.728 | 0.799 | 0.781 | 0.749 | 0.761 | 0.702 | 0.705 |
| mean of 5 | 0.729 | 0.690 | **0.750** | 0.737 | 0.714 | 0.715 | 0.687 | 0.679 |
| tuned index baseline, mean of 5 | 0.523 | 0.486 | 0.500 | 0.495 | 0.490 | 0.507 | 0.492 | 0.482 |

Per class, C01 (test):

| year | W | WV | V | S | I |
|---|---|---|---|---|---|
| 2019 | 0.757 | 0.542 | 0.767 | 0.451 | 0.782 |
| 2021 | 0.697 | 0.587 | 0.789 | 0.479 | 0.794 |
| 2023 | 0.615 | 0.716 | 0.771 | 0.428 | 0.791 |
| 2025 | 0.512 | 0.651 | 0.755 | 0.364 | 0.780 |
| 2026 | 0.473 | 0.666 | 0.750 | 0.350 | 0.776 |

**Reading.**
- **Up to two years from the training year, the urban test cell does not degrade:** −0.009 in 2019 and −0.005 in
  2023.
- From 2024 onwards C01 loses 0.04–0.07 mIoU. The loss is in **W and S**. **I (built-up), which drives BUILT
  alerts, is stable** (0.78–0.79).
- The index baseline drifts less over the same pixels (C01 −0.04 by 2026). Part of the model's drop is therefore
  more than label staleness. Labels are needed to separate the two.
- C04's low 2019–2020 values come from the rare classes: W IoU 0.58/0.53 and WV ≈ 0, with only a few thousand
  WV pixels. Without WV, C04 mIoU is 0.78 (2019), 0.75 (2020) and 0.85 (2021).
- Restricting to pixels where WorldCover 2020 and 2021 agree (85–94 % of each cell) changes the picture very
  little (`docs/eval/temporal_holdout.csv`, `*_stable` columns).

**2020 with WorldCover 2020 labels.** WorldCover 2020 (v100) is the only other edition, and it used a different
algorithm. Scoring 2020 dates against WorldCover-2020-based labels gives a mIoU 0.014–0.071 lower than scoring
them against WorldCover-2021-based labels: C01 0.598 vs 0.663, C04 0.588 vs 0.602. The baseline shows the same
pattern, smaller (0.009–0.033). This measures **how much the score depends on which weak-label product is the
reference**. It is not temporal degradation: v1 learned v200's style. Report weak-label mIoU differences smaller
than about 0.05 as noise.

## 3. Calibration of v1 probabilities  [weak-label agreement]

**Method.**
- Inputs are the uint8 product probabilities, i.e. exactly what the change engine thresholds with
  `landstate.ml_min_prob` (0.55).
- Top-label reliability uses 20 equal-width bins over all labelled pixels of every 2021 date: 33 M pixel-dates
  on C01.
- Temperature scaling, p ∝ p^(1/T), is fitted by NLL on a 176 k-pixel sample of val C04 2021 and applied to a
  180 k-pixel sample of C01 2021.
- Scripts: `llw/eval/temporal.py` (bins) and `llw/eval/calibration.py`.

| | ECE | mean confidence | agreement |
|---|---|---|---|
| test C01 2021 | **0.039** | 0.902 | 0.863 |
| val C04 2021 | 0.003 | 0.952 | 0.950 |
| C01 2023 / 2025 / 2026 | 0.051 / 0.065 / 0.071 | 0.906–0.910 | 0.856 → 0.838 |
| C01 2021 after temperature scaling (T = 0.91 from C04) | 0.047 | 0.909 | 0.862 |

Reliability on C01 2021 (selected bins; all 15 non-empty bins are in `reliability_C01_2021.csv`):

| confidence bin | share of pixels | mean confidence | agreement | gap |
|---|---|---|---|---|
| 0.50–0.55 | 2.7 % | 0.526 | 0.511 | −0.014 |
| 0.60–0.65 | 2.8 % | 0.624 | 0.578 | −0.045 |
| 0.70–0.75 | 3.4 % | 0.726 | 0.655 | −0.071 |
| 0.80–0.85 | 4.8 % | 0.825 | 0.739 | −0.085 |
| 0.90–0.95 | 10.7 % | 0.928 | 0.857 | −0.072 |
| 0.95–1.00 | 59.0 % | 0.989 | 0.968 | −0.021 |

At the engine's thresholds on C01 2021:

| `ml_min_prob` | pixels kept | agreement of kept pixels |
|---|---|---|
| 0.40 | 99.9 % | 0.864 |
| **0.55 (current)** | 96.3 % | 0.877 |
| 0.70 | 87.9 % | 0.906 |
| 0.90 | 69.7 % | 0.951 |

Per predicted class at 0.55–0.70 confidence:

| predicted class | agreement |
|---|---|
| **S** | **0.43** |
| V | 0.53 |
| **I** | **0.66** |
| W | 0.59 |

S is clearly over-confident, while I is slightly *under*-confident.

**Reading.**
- On the in-distribution rural val cell, v1 is well calibrated.
- On the urban test cell it is over-confident in the middle of the range, and the gap widens with time.
- A single temperature fitted in-domain makes the test cell slightly worse. The miscalibration is a **domain
  shift**, not a global scale problem, so treat `ml_min_prob` as a ranking threshold rather than a probability.
- Raising the threshold from 0.55 to 0.70 buys about +3 points of agreement at a cost of 8 % of pixels.

## 4. Change engine: sensitivity and stability  [operational proxy]

**Method.**
- All runs cover 2023-01 → 2026-10 (46 months) over 571 monitored assets.
- Counts come from each run's final tracker snapshot, one record per alert code. Script:
  `llw/eval/change_proxies.py`.
- **Version.** The published engine is `ml-438b51b1`: config `config/change.yaml` (variant D) with the change-engine
  code of commit `a85bd2a` (zone by area share, inside-area severity, one track per alert). Its current alerts are
  1344 rows, regenerated 2026-12-10 05:05–05:07 UTC. The engine key did not change with that code change because
  `ENGINE_VERSION` was not bumped.
- All proxies below use that current alert set. The comparisons use shadow replays run with the same code (the
  `llw/change/*.py` diff is identical to `a85bd2a`, checked by hash), each under its own engine key and without
  touching alerts:

| engine key | what it is |
|---|---|
| `ml-ce77a88b` | D_ref: D in ML mode. It reproduces the published alert set exactly (1344 alerts, pixel IoU 1.000). |
| `ml-f33c6074` | E: D with `revert_k_persistent: 3`. |
| `index-111d5969` | D_ref in index mode. |

The variant YAMLs are in `docs/eval/variants/`.

**"Reverted"** means the alerted change later disappeared: the track ended `TRANSIENT`. It is an upper-bound
proxy for false alerts, because some real changes also get reverted (e.g. temporary works or clearing).
Alerts raised in the last months had little time to revert, so the rate is also given for alerts with ≥ 12
months of follow-up (alert month ≤ 2025-10).

### 4.1 Volume, reverts and latency

| engine | alerts | per 100 assets / month | of which not reverted | revert rate | revert rate (≥ 12 mo follow-up) | latency first-seen → alert, median [IQR] days | first seen in first 3 monitoring months |
|---|---|---|---|---|---|---|---|
| ML, D (published) | 1344 | 5.12 | 2.39 | 53.3 % | 59.6 % | 239 [82–357] | 20.7 % |
| ML, E (`revert_k_persistent` 3) | 1434 | 5.46 | 2.62 | 52.0 % | 57.9 % | 242 [86–362] | 21.0 % |
| index, D | 1758 | 6.69 | 1.97 | 70.6 % | 83.2 % | 177 [59–268] | 6.4 % |

By stratum, published engine:

| stratum | assets | alerts | per 100 assets / month | revert rate |
|---|---|---|---|---|
| urban (C01) | 113 | 297 | 5.71 | 40.7 % |
| peri-urban (C02, C03) | 239 | 616 | 5.60 | 51.0 % |
| rural (C04, C05) | 219 | 431 | 4.28 | 65.4 % |
| index engine, same strata | | 356 / 860 / 542 | 6.85 / 7.82 / 5.38 | 63.8 / 71.4 / 74.0 % |

By type, published engine:

| type | alerts | revert rate | median latency (days) |
|---|---|---|---|
| BUILT | 646 | 37.8 % | 332 |
| FILL | 159 | 56.0 % | 331 |
| AGRI_INGRESS | 194 | 57.7 % | 82 |
| WATER_LOSS | 345 | 78.8 % | 60 |

By zone:

| zone | alerts | revert rate |
|---|---|---|
| ADJACENT_OUTER | 617 (46 %) | 35.7 % |
| INSIDE_GOVERNING | 641 | 69.0 % |
| BOUNDARY_UNCERTAIN | 71 | 62.0 % |
| INSIDE_BUFFER | 15 | 73.3 % |

The median time from alert to revert is 92 days (IQR 31–213).

### 4.2 Seasonality (published engine, by calendar month of the alert)

| | Jan | Feb | Mar | Apr–Jun | Jul | Aug | Sep | Oct | Nov | Dec |
|---|---|---|---|---|---|---|---|---|---|---|
| alerts | 131 | 58 | 31 | 4 | 100 | 191 | 151 | 102 | 338 | 238 |
| revert rate | 42 % | 45 % | 45 % | – | 80 % | 77 % | 66 % | 61 % | 40 % | 42 % |

- 43 % of alerts are raised in November–December, just after the monsoon confirmation window closes.
- Alerts raised during the monsoon (Jul–Sep) revert 66–80 % of the time. They are mostly WATER_LOSS and
  AGRI_INGRESS seen through clouds or with S1 only.
- Almost no alerts are raised in Apr–Jun, because confirmation requires a wet season.

### 4.3 ML vs index engine (same config D, same code)

| | value |
|---|---|
| ML alerts overlapping ≥ 1 pixel of an index alert | 81.0 % (1088 / 1344) |
| index alerts overlapping an ML alert | 74.5 % (1309 / 1758) |
| assets alerted by both / by either (Jaccard) | 278 / 396 = 0.70 |
| pixel IoU of the alerted-footprint unions | 0.51 |
| change type agrees on overlapping pairs | 66 %. The main disagreement is AGRI_INGRESS (ML) vs WATER_LOSS (index), in 105 pairs. |

The two engines largely flag the same places. The ML engine raises fewer alerts and fewer of them revert. Without
labels, "fewer reverts" is a stability property, not evidence of precision.

### 4.4 `revert_k_persistent` 2 → 3 (named as the next candidate in docs/dev/change-calibration-2026-11.md)

- The engine has one knob for all PERSISTENT/ALERTED tracks, so this raises it for confirmed **and** unconfirmed
  tracks. Lifting it only for confirmed tracks would need an engine change, which this eval did not make.
- E keeps 99.9 % of D's alerts (type agreement 95 %) and adds 90.
- The revert *rate* drops 1.3 pp, but the absolute number of reverted alerts **rises** from 717 to 745.
- **Verdict:** a third contradiction mostly delays reverts and lets more flickering tracks reach ALERTED. It does
  not remove flicker. Do not adopt it on proxy evidence. Revisit with labels: the scorer gives precision by
  `candidate_state`.
- The same comparison with the pre-2026-12-10 engine code gave the same picture: 1402 → 1490 alerts and 54.9 % →
  53.4 % revert rate (`data/eval/change_proxies_pre_fixes_code.json`).

**Note on counts.** The calibration doc (2026-11) counted "would-be alerts" from `change_candidate.history`, which
misses tracks alerted in their last touched month. It reported 1122 for ML D, against 1251 published alerts at
the time. The counts here come from the tracker's `alert_code` and match the `alert` table.

## 5. Ground truth: labelling kit  [ground truth — none yet]

`python -m llw.eval.labelkit export` drew a stratified sample of **250 of the 1344 current alerts**. The snapshot
was taken at 2026-12-10 05:16 UTC, after the 05:07 UTC regeneration, from engine `ml-438b51b1` (config D, code
`a85bd2a`). An earlier draft sample of the pre-fix 1251 alerts was discarded. The sample is made of:

- the top 30 alerts of the queue (severity × confidence), so precision@5–30 is exact;
- 220 alerts stratified by change type × severity × candidate state (22 strata, n ∝ √N, floor 3) and spread over
  all cells. Each row carries its sampling weight.

Composition: 128 ALERTED / 122 TRANSIENT. By cell, BUILT C01 34, C02 43, C03 12, C04 7, C05 12; every type ×
cell cell has at least 2 rows.

Each row has:
- the alert attributes and centroid;
- paths to the existing before/after true-colour, SWIR and class chips and the time series in
  `data/evidence/<alert_code>/`;
- an **Esri World Imagery Wayback** link centred on the alert (`#mapCenter=lon,lat,18`, the app's own URL
  format);
- a Google satellite link;
- empty columns `label` (TRUE_CHANGE / NO_CHANGE / UNSURE), `label_change_type`, `label_pre_existing`,
  `label_imagery_used`, `label_notes`, `labeller`, `labelled_at`.

A GeoPackage with the polygons, a 60-asset recall-audit layer and a static HTML viewer are written alongside.

- Guide: [LABELLING.md](LABELLING.md).
- Template: [label_sheet_template.csv](label_sheet_template.csv).
- Scorer: `python -m llw.eval.labelkit score <sheet>`. It reports weighted precision with Wilson CIs on the Kish
  effective n, precision@k, precision by type, severity, state, cell and stratum, false alerts per 100 assets
  per month by stratum with CIs, and the recall-audit miss rate.

**Scorer test (SYNTHETIC — random labels, not a result).** On a sheet filled with random labels, the scorer ran
end to end. For example, it reported "precision 0.276 [0.215, 0.347], n_eff 173" and "false alerts / 100 assets
/ month 3.44". The output file is stamped *SYNTHETIC* (`data/eval/labelling/*_SYNTHETIC_score.md`). **These
numbers say nothing about the engine.**

The earlier e2e manual review (e2e/REPORT.md §4) was a single tester reading 10 m chips for 12 alerts: about 2
supported, 4 inconclusive and 6 unsupported. It is an anecdote, not a precision estimate, and it is not counted
here.

## 6. Existing reports and tests, rerun

| what | result |
|---|---|
| `python -m llw.change.evaluate report` → `data/eval/change_report.md` | Regenerated after the 2026-12-10 alert regeneration. TGRAC consistency: Spearman(TGRAC "newly built-up", BUILT/FILL alert) is 0.05 (alerts) and 0.11 (candidates), i.e. essentially no association. Per-cell alert rates match §4.1 (C01 5.71 … C04 3.58 per 100 assets per month). TGRAC statuses pre-date the monitoring window, so this is a sanity signal only. |
| `pytest tests/test_ml_*.py` | 40 passed, including 13 bitemporal CD-zoo tests: FC-Siam-diff/conc, TinyCD-style and BIT-style shapes, overfitting a synthetic batch, and ChangeStar synthetic-pair labels. **The CD zoo has no real bitemporal labels and no measured accuracy**; these tests only show that the code runs and can learn. |

## 7. What these numbers do and don't mean

- **They do not tell you how often an alert is right.** No precision, recall or false-alarm rate has been
  measured. The only route to one is §5.
- **Weak-label mIoU is agreement with a cleaned global product**, not accuracy. The cleaning uses MNDWI, NDVI and
  BSI rules, and the evaluation labels are equally weak. WV is a spectral pseudo-label. F (earth fill) is not
  trained at all.
- **Differences below about 0.05 mIoU are within label noise.** That is how far the score moves just from
  swapping WorldCover 2021 for 2020 as the reference.
- **LOCO shows spatial variance, not a confidence interval.** There are 5 cells and only one urban cell, so the
  "urban" stratum is n = 1.
- **The temporal drop is an upper bound.** The reference map is frozen at 2021, so real change counts as error.
- **Calibration is measured against weak labels.** An ECE of 0.04 means "consistent with WorldCover", not
  "probabilities are right".
- **Revert rate is not a false-positive rate.** A real change can revert, and a false alert can persist, for
  example permanent shadow or a misregistered boundary. "Fewer reverts" (ML vs index, E vs D) is not evidence
  of higher precision.
- **The TGRAC statuses describe 2011 → 2023,** before most of the monitoring window. They cannot validate
  2023–2026 detections.

## 8. Reproduce

```bash
export PYTORCH_ENABLE_MPS_FALLBACK=1
# 1. LOCO CV (about 25 min per fold on M4)
for f in C01 C02 C03 C04 C05; do .venv/bin/python -m llw.eval.loco run --fold $f --epochs 10; done
.venv/bin/python -m llw.eval.loco summarize             # -> data/eval/loco_loco_unetpp_effb2_s2_e10.json
# 2+3. temporal hold-out + reliability (CPU, about 20 min; uses existing v1 products)
.venv/bin/python -m llw.eval.temporal check --cells C01  # 2021 labels rebuilt == training labels
.venv/bin/python -m llw.eval.temporal run --wc2020 --years 2019,2020,2021,2022,2023,2024,2025,2026
.venv/bin/python -m llw.eval.calibration
# 4. change-engine shadow replays (no alerts written) + proxies
for v in D_ref E_revert_k3; do
  .venv/bin/python -m llw.change.cli replay --mode ml --shadow --from 2023-01 --to 2026-10 --config docs/eval/variants/$v.yaml
done
.venv/bin/python -m llw.change.cli replay --mode index --shadow --from 2023-01 --to 2026-10 --config docs/eval/variants/D_ref.yaml
.venv/bin/python -m llw.eval.change_proxies --engines ml-438b51b1,ml-ce77a88b,ml-f33c6074,index-111d5969 \
    --pairs ml-ce77a88b:index-111d5969,ml-ce77a88b:ml-f33c6074,ml-438b51b1:ml-ce77a88b
# 5. labelling kit
.venv/bin/python -m llw.eval.labelkit export --n 250 --top 30 --n-audit 60 --seed 7
.venv/bin/python -m llw.eval.labelkit synth data/eval/labelling/label_sheet_<date>_alerts.csv   # scorer test only
.venv/bin/python -m llw.eval.labelkit score data/eval/labelling/label_sheet_<date>_alerts.csv
# 6. existing report + tests; tables for this page
.venv/bin/python -m llw.change.evaluate report
LLW_TEST_DB=llw_test_eval .venv/bin/python -m pytest -q tests/test_ml_*.py
.venv/bin/python -m llw.eval.tables                     # -> data/eval/tables.md + docs/eval/*.csv
```

Engine keys depend on the exact config and code. If `llw/change` changes without an `ENGINE_VERSION` bump, the
same key can refer to different semantics. That happened on 2026-12-10, which is why §4 uses fresh shadow replays.
