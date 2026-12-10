# `llw.imagery` — satellite ingestion (Sentinel-2 L2A, Sentinel-1 RTC)

Builds analysis-ready data (ARD) on the fixed processing-cell grid (CONTRACTS §2–§4) and records
provenance in `acquisition` / `cell_observation` (CONTRACTS §5).

```
python -m llw.imagery.cli ingest --cells all --sensor s2 --start 2019-01-01 --end 2026-10-31 --workers 14
python -m llw.imagery.cli ingest --cells C01,C02 --sensor s1 --start 2019-01-01 --end 2026-10-31 --months 6-11
python -m llw.imagery.cli coreg --cells all        # backfill co-registration QA
python -m llw.imagery.cli status                   # ARD counts per sensor/year/cell
python -m llw.imagery.harmonisation_check --cell C01   # radiometric evidence (E1/E2)
python -m llw.imagery.verify_harmonisation raw --cell C01   # cross-collection stable-pixel check (E3)
python -m llw.imagery.summary --runs               # measured counts / valid fraction / coreg / disk
nohup llw/imagery/run_pilot.sh s2 > data/ard/_logs/pilot_s2.log 2>&1 &   # detached, resumable pilot chain
```

| Module | Role |
|---|---|
| `stac.py` | STAC discovery, grouping by date, S2 gap detection + fallback, `acquisition` upserts |
| `s2_ard.py` | SCL-first valid check, windowed warped reads, harmonisation, mosaic, COG writing |
| `s1_ard.py` | PC RTC VV/VH → dB, mosaic, COG |
| `coreg.py` | phase-correlation co-registration QA (measure + flag only) |
| `cli.py` | orchestration: idempotency, parallelism, resumability, `pipeline_run` stats, READY files |
| `harmonisation_check.py` | empirical evidence for the S2 BOA-offset rule |
| `common.py` | GDAL env, retry/backoff, paths, sha256, processing_cell bootstrap |

## 1. Design

**Discovery (S2).** Earth Search `sentinel-2-c1-l2a` is the primary source: ESA Collection-1, reprocessed
at baseline ≥ 05.00 for the whole archive. Earth Search `sentinel-2-l2a` (original processing) is the
fallback. Both collections are searched per cell, one calendar year per request (pages of 100; Earth
Search returns HTTP 500 on larger pages). For each year, a year counts as a **gap year** when the primary
has fewer than 0.9 × the fallback's distinct dates. In a gap year, fallback dates that the primary lacks
are added. The per-year report is stored in `pipeline_run.stats.s2_gap_report`. Items are grouped by UTC
date (one orbit pass), with one item per MGRS tile; the highest processing baseline wins when the
fallback has duplicates. Every item goes into `acquisition`: id, collection, platform, datetime, gsd,
`s2:processing_baseline`, `eo:cloud_cover`, footprint MultiPolygon, self href, and licence
"Copernicus open".

**Discovery (S1).** Planetary Computer `sentinel-1-rtc` with `planetary_computer.sign_inplace`. Slices
are grouped by (UTC date, orbit direction). Asset hrefs are re-signed right before each read, because
SAS tokens expire during long runs. `acquisition.processing_baseline` holds
`{s1:product_timeliness}/{s1:orbit_source}`, because RTC items carry no IPF version.

**S2 ARD per (cell, date)** (`s2_ard.build_s2_ard`):
1. Read the SCL of every granule through a `WarpedVRT` onto the exact cell grid (nearest). SCL is a
   cheap 20 m band.
2. Order the granules: most clear pixels first (1 % bins). On ties, a granule already in EPSG:32644
   comes first, because it needs no resampling.
3. Build a per-pixel source index: the first granule where SCL is clear, otherwise the first granule
   with data. This is the contract's "first valid pixel", and cloudy pixels keep their SCL class.
4. If the cell valid fraction < 0.05, reflectance is **not read**. The date goes into
   `_skipped.parquet` (its acquisitions are still recorded).
5. Otherwise read the 10 reflectance bands of each contributing granule (bilinear; on the
   zone-44 tiles, which are exactly aligned, bilinear is an identity copy; zone-43 tiles are truly
   reprojected). **Harmonise** each granule separately (§2), then mosaic.
6. valid = SCL ∉ {0,1,3,8,9,10} ∧ all reflectance > 0. Co-registration QA (§4) runs, then the file is
   written as a DEFLATE COG (predictor 2, 512 blocks, no overviews), atomically (tmp + rename), with band
   descriptions and tags. `cell_observation` is upserted with bands, valid_fraction, ard_uri, sha256
   and run_id.

**S1 ARD**: VV/VH linear γ⁰ RTC are warped bilinearly onto the cell grid. PC RTC is already on an
aligned EPSG:32644 10 m grid, so this is an identity copy. Values are converted to dB; ≤ 0 and nodata
become NaN. The mosaic takes the first finite pixel, and the output is float32 with NaN nodata. Tags
record orbit state, relative/absolute orbit, orbit source and acquisition ids.
valid_fraction = fraction of pixels where both VV and VH are finite.

**Idempotency / resumability.** Before work starts, each (cell, date) is checked:
- A `cell_observation` row exists with the same acquisition ids, and the file's sha256 matches:
  skip.
- A file exists with matching `acquisition_ids` tag but has no DB row (crash between write and
  upsert): register it without downloading.
- The date is listed in `_skipped.parquet` with the same ids: skip.

Files are written via tmp + `os.replace`, so a crash never leaves a half-written ARD under the final
name. The skip log and coreg CSV are flushed every 100 tasks and at exit, including on failure.
`pipeline_run` gets status OK / PARTIAL (some failures) / FAILED / INTERRUPTED plus stats.

**Parallelism.** A `ThreadPoolExecutor` runs (cell, date) tasks with ≤ 16 workers (each task's
reads are sequential, so ≤ 16 concurrent COG requests). Submission is bounded at 2 × workers, so
memory stays flat. GDAL releases the GIL during reads and warps. GDAL env:
`GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR`, `AWS_NO_SIGN_REQUEST=YES`, `GDAL_HTTP_MAX_RETRY=5`,
`GDAL_HTTP_RETRY_DELAY=2`, HTTP/2, multirange, `CPL_VSIL_CURL_CACHE_SIZE=256 MB`, `VSI_CACHE`,
`GDAL_CACHEMAX=1024`. Python-level retries add exponential backoff with jitter for each read and
each STAC page.

## 2. Radiometric harmonisation (processing baseline 04.00 offset) — evidence and decision

ESA processing baseline 04.00 (from 2022-01-25) adds `BOA_ADD_OFFSET = -1000` to L2A: reflectance =
(DN − 1000)/10000. The contract wants reflectance×10000 without the offset for every date. How each
mirror stores DN was **measured** rather than assumed from metadata, in three experiments (reproducible
with `harmonisation_check.py` and `verify_harmonisation.py`; CSVs in `data/ard/_harmonisation_*.csv`).

**E1 — dark-object statistic per (collection, baseline, flag)**, C01, 85 clear items 2018–2026. The
statistic is p1 of the per-pixel minimum over the 10 bands on SCL-clear pixels, raw DN:
- `sentinel-2-c1-l2a`, every baseline 05.00…05.13 (2018–2026, i.e. the 2019–2021 reprocessing too): 1107–1445.
  **The offset is present in every c1 item.** STAC agrees: `s2:processing_baseline` ≥ 05.00 and
  `raster:bands` scale 0.0001, offset −0.1.
- `sentinel-2-l2a`, baselines 00.01/02.xx/03.xx: 133–779, no offset (as expected before 04.00).
- `sentinel-2-l2a`, `earthsearch:boa_offset_applied=true` (04.00, 05.xx): 9–449. **No offset in the
  data, even though `raster:bands.offset` says −0.1** (that metadata is stale for this mirror).
- `sentinel-2-l2a`, 04.00 with flag **false**: *both states occur.* 2022-01-28/02-02 items: 1147–1335
  (offset present). The 2022-10-30 item: water B12 median 140, min 51 (no offset). With flag false at
  05.11/05.12 the offset is absent. **This combination is ambiguous in metadata.**
- Same scene in both mirrors (2021-03-29, 43QHV, water pixels): B12 median 1344 (c1) vs 344 (l2a), so
  exactly +1000 in c1.

**E2 — robust detector, including cloudy scenes** (C02, 115 random items, scene cloud ≤ 70 %). In partly
cloudy c1 scenes, p1 drops to 694–864: SCL misses some shadow/haze pixels, and dark water legitimately
falls below 1000 DN when the offset is present. **p1 is not a valid detector.** p5 of the per-pixel
minimum separates the classes on every item of known state with ≥ 5 % clear pixels (n = 98): offset
present ≥ 1083, absent ≤ 928.

**E3 — cross-collection, stable pixels** (`verify_harmonisation raw`, C01, all 2022 l2a items with
scene cloud < 40 % paired with the nearest c1 item of the same MGRS tile, ≤ 20 days apart; 38 items,
76 item×class rows). Stable pixels are those clear in both and of the same SCL class in both: water
(class 6, reservoirs/tanks) and built-up/bare (class 5). Median raw-DN difference c1 − l2a over B02,
B04, B08, B11 and B12:
- **Same-datatake pairs** (2022-12-19, 2022-12-24 with flag true; 2022-03-19 with flag **false**, 05.10):
  +995 … +1041, mostly exactly +1000. These l2a items have no offset.
- 2022-02-27, 04.00, flag false, built-up: +120/+137. **This l2a item carries the offset.** A rule
  of "flag false ⇒ no offset" would therefore be wrong.
- Every decisive pair (63 of 76 rows; undecided = seasonal water change, |diff − 0| and |diff − 1000| both
  ≥ 250) agrees with the pipeline's decision: **63/63, 0 disagreements**. Built-up pixels decide 38/38.

**Decision implemented in `s2_ard.boa_offset` / `empirical_offset`:**
| case | DN offset subtracted | basis |
|---|---|---|
| any collection, baseline < 04.00 | 0 | ESA definition; E1 |
| `sentinel-2-c1-l2a` (all dates 2017–2026) | **1000** | E1, same-datatake pairs (E1, E3) |
| `sentinel-2-l2a` with `boa_offset_applied=true` | 0 | E1, E3 same-datatake pairs |
| `sentinel-2-l2a`, ≥ 04.00, flag false/missing | **decided from the data**: p5 min-band ≥ 1060 → 1000, ≤ 960 → 0, otherwise the granule is excluded from the mosaic (never guessed); needs ≥ 20 000 clear px | E1–E3 |

Definitive rules are never overridden by the detector. Their disagreements are only counted
(`pipeline_run.stats.boa_offset_detector_disagreements`; tag `boa_offset_per_granule` records
`item:offset:source:stat`). After subtraction, a valid pixel with reflectance ≤ 0 is stored as 1, so 0
stays nodata. The count is tagged (`clipped_pixels`) and summed in run stats. Post-run check on the
finished ARDs: `verify_harmonisation ard` compares each fallback-collection date with the nearest
c1-built ARD on stable pixels (§5).

## 3. Results of the pilot run (measured 2026-11-07, 5 cells, 525.5 km² total)

Runs: `INGEST_S2` 2021 (priority; `READY_2021_S2`), `INGEST_S2` 2019-01-01..2026-10-31 (`READY_S2_ALL`),
`INGEST_S1` 2019-01-01..2026-10-31, first Jun–Nov then all months (`READY_S1_ALL`). There were **0 failed
tasks** in all final runs. Full tables: `data/ard/_logs/summary_final.md`
(`python -m llw.imagery.summary --runs`).

**S2 ARD written** (one per cell-date with SCL-valid ≥ 0.05):

| year | C01 | C02 | C03 | C04 | C05 | all |
|---|---|---|---|---|---|---|
| 2019 | 50 | 50 | 53 | 87 | 55 | 295 |
| 2020 | 44 | 46 | 48 | 83 | 51 | 272 |
| 2021 | 50 | 48 | 52 | 69 | 51 | 270 |
| 2022 | 51 | 51 | 51 | 84 | 46 | 283 |
| 2023 | 52 | 53 | 53 | 75 | 52 | 285 |
| 2024 | 51 | 49 | 51 | 71 | 56 | 278 |
| 2025 | 59 | 57 | 63 | 75 | 70 | 324 |
| 2026 (to Oct) | 51 | 52 | 56 | 60 | 55 | 274 |
| **all** | 408 | 406 | 427 | 604 | 436 | **2281** |

**S2 dates skipped** (valid < 0.05, listed in `_skipped.parquet`): 1261 in total (C01 187, C02 189, C03
168, C04 558, C05 159), i.e. 36 % of 3542 cell-dates. C04 lies in the side-lap of two relative orbits:
~145 dates/yr (twice the other cells), but more of them are cloudy.

**S2 valid_fraction of written ARD**: q10 0.12, q25 0.42, median 0.98, q75 1.00. By bin: [0, 0.05) 2 (a
granule excluded after the SCL check, see below); [0.05, 0.25) 406; [0.25, 0.5) 233; [0.5, 0.75) 207;
[0.75, 0.9) 131; [0.9, 0.99) 195; ≥ 0.99 1107.

**S2 sources**: 2022 is the c1 gap year: 6 c1 dates vs 73 in `sentinel-2-l2a`, so 67 dates per cell
came from the fallback. 2019 is partial: c1 56–57 vs 73 dates, so 16–17 per cell were filled. In total
353 ARDs were mosaicked from the fallback and 1928 from c1.

**Harmonisation in production** (fallback granules across all cells):
- 148 offset 0 by metadata, with the detector agreeing; 4 offset 0 by metadata only (too few clear
  pixels to check).
- **19 offset 1000 decided from data** (04.00 with flag false, Jan–Feb 2022).
- 4 offset 0 decided from data.
- **5 granules excluded**: 3 with p5 1055–1059, inside the inconclusive band; 2 with too few clear
  pixels.
- 31 c1 granules where the detector disagreed with the definitive rule; the rule was kept (QA count).
- 25.95 M valid pixels with reflectance ≤ 0 after subtraction were stored as 1 (dark water, mostly
  SWIR).

ARD-level check (`verify_harmonisation ard`, 606 fallback-date × class pairs vs the nearest c1 ARD):
built-up pairs ≤ 10 days apart are all within ±330 DN. The pairs with |diff| > 600 are either water-only
or 40–125 days apart across monsoon onset (fallback brighter: haze/season). For every one of them, the
raw DN of the granule proves no offset was present (p5 stat 180–932, whereas every offset-bearing item
ever measured had ≥ 1083), so 0 was correct.

**S1 ARD** (RTC, track 165 descending, plus 2 ascending items over C01 in 2019–20): C01 241, C02 241,
C03 240, C04 235, C05 239 = **1196**, i.e. 40/yr in 2019 (S1A+S1B), 27–32/yr after the S1B loss
(Dec 2021). valid_fraction ≥ 0.99 for 1193; three partial slice-edge dates. Full history ran, so there
was no need to restrict to Jun–Nov.

**Co-registration QA** (B08 vs per-cell reference 2021-03-09, or 2021-03-04 for C04):
- 1498 dates measured, 774 `insufficient` (< 3 fully clear 256 px tiles), 5 references.
- Median |shift| per cell 0.155–0.220 px, p90 0.36–0.42 px.
- **Flagged > 0.5 px: 76 (5.1 %)**.
- By source: c1 2.6 % flagged (median 0.184 px), fallback `sentinel-2-l2a` 17.6 % (median 0.255 px);
  2019 has 18.8 % flagged, other years 0.5–6 %. The original pre-Collection-1 processing (baselines < 04.00,
  without the improved geometric refinement) is measurably less well registered.
- The largest values (C04 2020-07-02: 2.26 px) have low peak height (0.05) and are monsoon dates.
  Treat `coreg_peak` < 0.1 as low-confidence.

## 4. Throughput, storage, extrapolation (measured)

Link: home broadband from India to AWS us-west-2 / Azure West Europe; the machine-wide receive rate
saturated at ~18–21 MB/s. CPU was ~25 % busy, so **the run is network-bound**.

| | S2 full run | S1 full run |
|---|---|---|
| cell-date tasks | 3114 (2011 written, 1103 skipped after SCL only) | 589 (all written) |
| wall time | 7306 s | 792 s |
| tasks / min (14 / 8 workers) | 25.6 | 44.6 |
| seconds per task (p50 / p95) | 28.4 / 88.8 | 8.4 |
| effective wall s per cell-date | 2.35 | 1.34 |
| download (machine-wide, upper bound) | 133.2 GB, 18.2 MB/s, ≈ 43 MB per cell-date | 20.2 MB/s |
| single isolated S2 task (GDAL VSI stats) | 35.4 MB in 26 GETs, 19 s (one granule) | — |

S2 per-task cost depends on the number of granules: 1 (C04), 2 (C01–C03), 3–4 (C05).

**Storage** (`data/ard` total 50 GiB):
- S2: 43.9 GB / 2281 files, 16.7–24.2 MB per file depending on texture and cell size.
- S1: 10.3 GB / 1196 files, 7–10 MB per file.
- Per km²-year: **S2 ≈ 10.7 MB** (43.9 GB / 525.5 km² / 7.83 yr), **S1 ≈ 2.5 MB**. Per pilot
  cell-year (~105 km²): S2 ≈ 1.1 GB, S1 ≈ 0.26 GB.
- Download per km²-year of archive ≈ 37 MB (S2, upper bound).

**Extrapolation to Telangana (~112,000 km² ≈ 1070 cells of 105 km²)**, linear in area, *same link*:
- storage ≈ 1.2 TB/yr S2 + 0.28 TB/yr S1 ≈ **1.5 TB per archive year** (≈ 11.5 TB for 2019–2026);
- S2 download ≈ 4.2 TB per archive year;
- time ≈ 1070 cells × ~73 dates × 2.35 s ≈ **51 h per archive year of S2** on this ~20 MB/s link
  (≈ 17 days for 2019–2026); monthly increment ≈ 1070 × 6 dates ≈ 4.2 h S2 + ~1 h S1.

Throughput scales with bandwidth, not CPU. Running in AWS us-west-2 (same region as the buckets) should
cut this by an order of magnitude; that is not measured here. Statewide, reading whole MGRS tiles once
per date (Telangana ≈ 20 tiles) instead of per-cell windows would avoid re-reading the overlap between
neighbouring cells.

## 5. Known limitations / open issues

- **Mirror completeness.** The 2022 and early-2019 dates come from the older `sentinel-2-l2a`
  processing (baselines 02.xx–04.00). After harmonisation they are on the same reflectance scale, but
  not the same processor version: small systematic differences remain (same-datatake 02.13/02.14 vs
  05.00 dark-object differences of ~10–50 DN), and geometric registration is worse (17.6 % flagged vs
  2.6 %). Production should take ESA Collection-1 for 2022 from CDSE once the mirror is complete.
- 5 fallback granules were excluded because their offset could not be decided (p5 in 960–1060, or too few
  clear pixels). Those pixels are nodata in their ARD; 2 ARDs have valid < 0.05 as a result.
- Co-registration is measured and flagged only, never applied. 34 % of dates are `insufficient` (cloudy).
  Low `coreg_peak` values (< 0.1) are unreliable.
- SCL-based masking misses some haze and thin-cloud shadow (seen in the monsoon brightening above);
  downstream should use `valid_fraction` thresholds and robust statistics.
- `cell_observation` does not store the STAC collection; read the `stac_collection` tag or join
  `acquisition`.
- One ARD per cell-date: for S1, if two orbit directions fall on the same UTC date, the larger
  coverage wins (none observed).
- The network-throughput figure is machine-wide (`netstat`), so it is an upper bound.
- Orphaned `pipeline_run` rows from crashed or stopped attempts were closed as FAILED with a note. The
  work was completed by later idempotent runs.

