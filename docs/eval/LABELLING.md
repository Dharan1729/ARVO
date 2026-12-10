# Labelling guide: verifying change alerts

Every accuracy-like number in this project so far is either *weak-label agreement* or an *operational proxy*
(see [RESULTS.md](RESULTS.md)). Human labels are what turn them into real precision. This guide explains how to
label the sampled alerts so that the scorer can compute precision@k, precision by type, severity and state, and
false alerts per 100 assets per month, each with a 95 % confidence interval.

## 1. What you get

`python -m llw.eval.labelkit export` writes these files to `data/eval/labelling/`:

| file | content |
|---|---|
| `label_sheet_<date>_alerts.csv` | about 250 sampled alerts, one row each, with empty label columns. **Fill this in.** |
| `label_sheet_<date>.gpkg` | the same rows with alert polygons (layer `alerts_to_label`), plus `assets_to_audit`. Open it in QGIS. |
| `label_sheet_<date>_audit.csv` | 60 monitored assets that raised **no** alert, for the optional recall audit (section 6). |
| `label_sheet_<date>_review.html` | a viewer: one card per alert with the before/after chips and links. Open it from that folder so the image paths resolve. |
| `label_sheet_<date>_meta.json` | snapshot time, engine key, population counts per stratum and per cell. Needed by the scorer. |

A template with the column layout is in [`label_sheet_template.csv`](label_sheet_template.csv).

**How the sample is drawn.**
- The 30 alerts at the head of the queue (ranked by severity × confidence) are always included. This makes
  precision@5 to @30 exact for the queue.
- The remaining ~220 alerts are stratified by change type × severity × candidate state (`ALERTED`, or
  `TRANSIENT` = the change later reverted), and spread across the five cells.
- `sampling_weight` is the number of alerts each row stands for. **Do not edit it, and do not drop rows.** If
  you cannot judge a row, label it `UNSURE`.

## 2. Evidence for each alert

1. **Sentinel-2 chips** (`ev_*` columns, under `data/evidence/<alert_code>/`):
   - `chip_before`/`chip_after` are true colour;
   - `swir_*` are SWIR false colour, where fresh earth fill and dry soil are bright;
   - `class_*` are the model's land-state maps;
   - `timeseries` shows water area over 36 months.

   In the chips, yellow is the governing lake boundary, the dashed cyan line is the buffer, and magenta is the
   change polygon.
2. **Esri World Imagery Wayback** (`wayback_url`). It opens centred on the alert centroid at zoom 18. Use the
   timeline on the left to choose a release close to the **before** date (2019–2022, the reference period) and
   one close to the **after** date (the alert month or later), then swipe or compare.
   - If the link does not centre correctly, paste the `lat, lon` from the sheet into the search box.
   - Releases are irregular, and the image capture date can differ from the release date. Click the map to see
     the capture date, and write the dates you compared in `label_imagery_used`.
3. **Google satellite** (`google_maps_url`) is a second, undated, recent view. Use it only to confirm the
   current state, never the date of a change.

Esri and Google imagery may be used for **visual reference only**. Do not trace or redistribute it (see the
licence notes in docs/05 §5.7).

## 3. The label

Judge the **magenta polygon**. Ask whether the change claimed by `change_type` physically happened on that
ground, **within or close to the monitoring window** (2023-01 to 2026-10, relative to the 2019–2022 reference).

| `label` | use when |
|---|---|
| `TRUE_CHANGE` | High-resolution imagery shows the claimed kind of change covering a substantial part (roughly ≥ 30 %, or ≥ 500 m²) of the polygon, appearing after the reference period. |
| `NO_CHANGE` | The ground looks the same before and after, or the "change" is seasonal: a dry bed in the dry season, the lake full in both images, or a crop cycle on a normally dry bed. |
| `UNSURE` | Cloud, no usable high-resolution image near the dates, or a change that is real but ambiguous. Explain in `label_notes`. |

What each change type claims:

| `change_type` | counts as TRUE_CHANGE | does not count |
|---|---|---|
| `BUILT` | new roofs, paved surfaces, compound walls, roads or plots with structures | bare soil, dry bed, construction that was already there in 2019–2022 |
| `FILL` | dumped earth or debris, levelled or raised ground, new embankments or bunds | natural dry tank bed, ploughed field |
| `AGRI_INGRESS` | cultivation (bunds, crop rows) on what was water or aquatic vegetation **in the wet season** | dry-season cultivation of a bed that is normally dry then (not an alert by design) |
| `WATER_LOSS` | the water spread is smaller than its usual extent for that season, *and* not because of a drought year | lake full in both images; normal seasonal drawdown |

Optional columns:
- `label_change_type`: if the change is real but of another type, enter the correct type (e.g. the alert says
  BUILT but it is FILL). Still label the row `TRUE_CHANGE`.
- `label_pre_existing`: `YES` if the change was already visible **before 2023** and the alert only picked it up
  late. This is a known failure mode: about 20 % of alerts were first seen in the first three monitoring
  months. Label such rows `NO_CHANGE` for precision, and mark `YES` here.
- `label_notes`, `labeller` (initials), and `labelled_at` (ISO date).

**Not a legal determination.** You are labelling physical change visible in imagery. You are not deciding
whether it is an encroachment.

## 4. Practicalities

- **Time.** Budget about 2–3 minutes per alert, so 250 alerts take about 10 hours. Time the first 20 and write
  the result in the notes.
- **Blindness.** Labellers should not look at `severity`, `confidence` or `candidate_state` before deciding. Hide
  those columns in your spreadsheet.
- **Double labelling.** About 10 % of rows (for example every row whose `queue_rank` ends in 0) should be labelled
  independently by a second person. Keep both in a copy of the sheet with a different `labeller`; agreement
  (Cohen's κ) is reported separately.
- **Order.** Label the rows in a random order (sort by `alert_code`), not by queue rank.

## 5. Scoring

```bash
.venv/bin/python -m llw.eval.labelkit score data/eval/labelling/label_sheet_<date>_alerts.csv
# -> ..._score.json and ..._score.md
```

The scorer reports:

- **precision**, weighted to the full alert population, with a Wilson 95 % CI on the Kish effective n.
  `UNSURE` is excluded, and a pessimistic bound that treats `UNSURE` as false is also given;
- **precision@k** for k = 5, 10, 20, 25, 30 (exact for the queue head);
- **precision** by change type, severity, candidate state, cell and urban/peri-urban/rural stratum;
- **false alerts per 100 assets per month** = alerts in the stratum × (1 − precision) / (assets × 46 months),
  with a CI;
- the **recall audit** (if filled): missed assets and the miss rate with a CI.

To test the scorer without real labels:
`python -m llw.eval.labelkit synth <sheet>_alerts.csv` writes `..._SYNTHETIC.csv` with **random labels**. Every
output from it is stamped *SYNTHETIC* and is not a result.

## 6. Optional: recall audit

`label_sheet_<date>_audit.csv` lists 60 randomly chosen monitored assets that raised no alert. For each one, use
Wayback to decide whether a **new** BUILT, FILL, AGRI_INGRESS or WATER_LOSS change of at least about 500 m²
appeared inside the governing boundary or its buffer during 2023-01 to 2026-10. Fill in `audit_has_new_change`
(`YES`/`NO`) and `audit_change_type`. Then `missed assets ≈ YES share × 226` non-alerted assets (the weight is in
the sheet).

## 7. Feeding results back

Once at least ~100 alerts are labelled:

1. Run the scorer and paste its markdown into [RESULTS.md](RESULTS.md) §5, marked **ground truth**.
2. Recalibrate `alerts.min_confidence`, the severity cut-offs and `ml_min_prob` against precision.
3. Retire proxy-only claims, such as "fewer reverts means better", that the labels contradict.
