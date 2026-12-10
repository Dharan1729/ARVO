# llw.registry — asset registry

Turns the public waterbody sources for Telangana into canonical **assets**. Each asset has typed boundaries, external identifiers and match decisions you can audit. Owns the tables listed in `docs/dev/CONTRACTS.md` §5.

```bash
.venv/bin/python -m llw.registry.cli all --scope pilot     # migrate + steps 1–6; idempotent; ~15 s on re-runs
.venv/bin/python -m llw.registry.cli reconcile --scope state --dry-run   # statewide, report only (~35 s)
.venv/bin/python -m llw.registry.calibrate                 # reproduce the score calibration (statewide, ~15 s)
.venv/bin/python -m pytest -q tests/test_registry_*.py     # 47 tests (DB tests skip if PostGIS is down)
```
(Run pytest as `python -m pytest`. The venv's editable-install `.pth` file has the macOS "hidden" flag, so Python 3.11 skips it and plain `.venv/bin/pytest` cannot import `llw`. Fix for everyone: `chflags nohidden .venv/lib/python3.11/site-packages/__editable__.llw-0.1.0.pth`.)

## Steps (each records a `pipeline_run` REGISTRY_* with stats)

| # | Module | What it does |
|---|---|---|
| 0 | `cli migrate` | applies `db/migrations/002_registry.sql`: `asset.seed_key`, `asset_source_link.match_detail`, unique snapshot sha, unique *current*-boundary indexes |
| 1 | `sources.py` | 11 `data_source` rows; one `source_snapshot` per raw file (sha256, record count, server count from the download log; `retrieved_at` = file mtime); **all features statewide** into `source_record` via COPY (297,022 records, ~30 s). Attributes are verbatim (whitespace strings kept). Geometry is stored as served (2-D, 4326) with a `geom_valid` flag. A file whose sha256 is already loaded is skipped. |
| 2 | `cells.py` | `processing_cell` from `llw.grid.load_pilot_cells()`: affine `[a,b,c,d,e,f]`, width/height, geom = configured WGS84 bbox |
| 3 | `admin.py` | `admin_unit`: STATE `TG`, 33 DISTRICT `D-<NAME>`, 10,925 VILLAGE (`vlgcd11`), 630 MANDAL `M-<DIST>-<MANDAL>` **derived by dissolving villages** by (district, MANDAL_NAME), because TIS L8 has no geometry. Skipped when already built from the current snapshots (`admin --force` rebuilds). |
| 4 | `reconcile.py` | builds the assets (below) |
| 5 | `boundaries.py` | MAPPED rows, governing pointer, BUFFER_DERIVED rows, GO legal_instrument |
| 6 | `export.py` | `data/registry/assets_pilot.gpkg`: layers `assets` (governing geom, reference status flattened, identifiers, # proposed links) and `boundaries` (all rows, incl. `is_governing`, `valid_to`) |

Village codes: a `vlgcd11` value is used directly if it is unique. If several rows share it and have the same names, they are dissolved into one unit. If rows sharing it name different villages, each becomes `<code>/<OBJECTID>` (143 rows). A blank code becomes `TISV-<OBJECTID>` (230 rows, mostly "Forest"). Village-layer district spellings (`Medchal_Malkajgiri`, `Hanamkonda`) are mapped to the L5 districts by where the villages' representative points fall (agreement 100 %).

## Reconciliation

1. **Seeds**: every TGRAC L29 polygon becomes an asset with a MAPPED, governing outline (reason "mapped outline — no notified FTL available"). L29 records that duplicate an earlier one (IoU ≥ 0.95) are merged into it (`auto_duplicate`; 28 statewide, 0 in the pilot).
2. **Polygon matching**, in this order: L34, BaseLayers L14, SOI L32, Satellite-2022 L31. Candidate pairs come from an STRtree (overlap ≥ 1 m²) and are scored in EPSG:32644. Assignment is greedy and one-to-one: each asset accepts at most one record per source, and each record is accepted by at most one asset. A second pair scoring ≥ 0.75 is downgraded to PROPOSED with `conflict` noted in `match_detail`.
3. **Coverage union**: an L34 or L14 polygon with no ACCEPTED or PROPOSED pair becomes a new asset, with its own MAPPED outline as governing. L14 polygons are first matched against L34-seeded assets.
4. **Jal Dharohar points**: a point inside the polygon or within 30 m becomes a candidate. The village part of the score uses an exact census `village_code` = `vlgcd11` match where possible, otherwise village-name similarity. Assignment is one-to-one.
5. **HMDA list** (no geometry): matched on village and name only. It is ACCEPTED only when name ≥ 0.9, village ≥ 0.85 and the match is unique in both directions; otherwise it is PROPOSED.
6. **Asset attributes**:
   - `kind`: L29 `WBC=Reservoirs` gives RESERVOIR. Otherwise the name decides (kunta → KUNTA; cheruvu/cheru/tank → TANK; reservoir; pond). Otherwise a category containing "tank" gives TANK, and anything else is LAKE.
   - `primary_name`: from the seed name, then an accepted L34 name, then an accepted HMDA name.
   - Admin units: the village containing the governing polygon's point-on-surface.
   - `priority`: 1 if the asset is in GHMC/ORR/HMDA (L29 `Admin`, or TIS L27 zones for non-L29 assets) or has any built-up status; 2 if it has any encroachment status (TGRAC 2011/2023, or census `waterbody_encroached=Yes`); otherwise 3.
   - `reference_status`: WBS_2011, WBS_2023, Admin and WBCP from L29, labelled as TGRAC's interpretation.
   - Survey numbers: `SURVEY_NO` comes from L29 `Base_Syno` and from the census `khasra_number` of accepted census links.
7. **Write**: assets are upserted by `asset_code`; codes are re-used through `seed_key`. A re-run never overrides a link decided by a human (`decided_by` ≠ `llw.registry`). Assets a run no longer produces are RETIRED (`valid_to` set), never deleted.

**Pilot = statewide restricted to the cells.** The pilot reconciles a *halo*: starting from the cells, it takes the transitive closure of polygon records lying within about 65 m of one another (2 rounds), plus census points near them. This halo is reconciled exactly as the statewide run would reconcile it, and then only assets that overlap a cell by at least 1 m² are written. Neighbouring features outside the cells therefore still compete for matches and still affect whether a polygon counts as an orphan. Verified on a scratch DB: a statewide run followed by a pilot run gave identical asset and link hashes (0 inserts, 0 link writes).

### Scores and thresholds (`scoring.py`)
Decision bands are fixed by the spec: **ACCEPT ≥ 0.75**, **REJECT < 0.30**, and PROPOSED in between (human review).

Polygon score = weighted mean over the components that are available (a missing name or village is left out, not counted as a mismatch):
`0.45·min(1, IoU/0.6) + 0.35·containment + 0.10·name_sim + 0.10·village_sim`.

Why (measured statewide with `calibrate`):
- **Median best IoU is low even for true matches.** L29 against L34 / L14 / SOI / L31 gives 0.40 / 0.54 / 0.36 / 0.58 (matches docs/02 §2.4). Even pairs whose names agree have median IoU 0.53 and median containment 0.80, because the layers differ by definition (full-tank outline vs water spread vs toposheet epoch).
- **So IoU is rescaled.** Raw IoU against 0.75 would accept only a small minority of true pairs. IoU ≥ 0.6 counts as full agreement.
- **Containment covers the "subset" case** (one outline inside the other) but gets a lower weight than IoU. A small kunta can sit inside a large tank outline.
- **Names are weak evidence.** The same tank often has different local names ("Pedda" vs "Oora" Cheruvu): pairs with dissimilar names still have median IoU 0.37.
- **Resulting shares** (accept / propose / reject) for mutual-best pairs: L34 58/35/6 %, L14 80/17/3 %, SOI 59/32/9 %, L31 83/15/3 %. For slivers against neighbours: 0 % accepted and ~70 % rejected.

Point score: `0.6·(1 − d/30 m) + 0.4·village`. HMDA score: `0.6·name + 0.4·village`.

Name normalisation (`names.py`):
- Lowercase.
- Bracketed aliases become separate variants.
- Drop digits.
- Strip generic words (cheruvu/cheru/chervu/kunta/kunt/tank/lake/pond/talab/…), including when glued to the name ("Ralakunta").
- Collapse spaces.

For scoring only, a phonetic key is also applied: aa/ee/oo, aspirates, w→v, doubled letters, final e/y→i, leading v before u, spaces removed. When the two names carry different kind words (cheruvu vs kunta), the similarity is multiplied by 0.85.

### Boundaries
- **MAPPED**: one row per ACCEPTED polygon link, with `lstatus` NONE, `capture_method` `source_as_is` and `source_record_id` set. If the source geometry was repaired with make_valid, this is stated in `edited_reason`.
- **BUFFER_DERIVED**: the governing polygon buffered by 30 m if its area is ≥ 10 ha, else 9 m. The buffer is computed in EPSG:32644 and stored as waterbody plus ring. `lstatus` is NONE. It links to `legal_instrument` "GO Ms No 168 (2012)", and both the rule text and the instrument say **to be verified against GO text**.
- **Area**: `area_m2` is computed on the geography.
- **Versioning**: rows are versioned rather than overwritten (`valid_to`), and unique partial indexes prevent duplicate current rows.

## Results (live DB, 2026-11-07)
- **Assets**: 571 current (C01 113, C02 124, C03 115, C04 88, C05 131), plus 1 RETIRED (TG-C05-0116, see open issues).
  - By seed: L29 400, L34 132, L14 39.
  - By kind: TANK 468, KUNTA 96, LAKE 7.
  - By priority: P1 368, P2 45, P3 158.
- **Links** (accepted / proposed / rejected):
  - L34: 154 / 124 / 46
  - L14: 233 / 139 / 50
  - SOI: 194 / 130 / 67
  - L31: 237 / 97 / 27
  - Jal Dharohar: 50 / 46 / 5
  - HMDA: 14 / 26 / –
  - **562 PROPOSED links need human review.**
- **Boundaries**: 1,389 MAPPED and 571 BUFFER_DERIVED current (64 at 30 m), 0 invalid. Every MONITORED asset has a governing boundary.
- **Repairs**: 0 needed in the pilot. Statewide: L29 26, L34 33 (+3 null geometries), L14 3, SOI 28, L31 1, villages 8.
- **Statewide end-to-end** (scratch DB, empty start): 51,302 assets, 198,323 links, 190,242 boundaries in **2 min 10 s**. Step times: sources 27 s, admin 12 s, reconcile 41 s, boundaries 37 s, export 12 s.

## Known limitations / open issues
- **Nothing here is legal.** Governing = MAPPED outline, because no notified FTL vectors exist. HMDA FTLs are scanned images: georeferencing them is the next step (`FTL_*` boundary types, which take precedence over MAPPED).
- **GO 168 buffer rule is unverified.** The GO text, issue date and issuing department still need to be confirmed.
- **TGRAC FIDs are service-local.** A republished layer can renumber them. `seed_key` would then point at different features, so a new L29 snapshot should be reconciled with a review of retired/new assets.
- **Priority 1 dominates the HMDA cells.** C01–C03 lie inside the HMDA zone, so 368 of 571 assets are P1 under the specified rule. The rule may need tiers inside HMDA.
- **67 pairs of current assets have overlapping governing outlines.** These are mainly L34/L14 orphans that only slightly touch an L29 outline (score < 0.30). They may be adjacent kuntas or digitising offsets, so they deserve review.
- **46 pilot assets extend beyond their cell's raster grid** (they straddle the cell edge). Imagery and ML should clip or extend the grid for them.
- **HMDA uniqueness is counted among written assets only.** Pilot and state could differ for an HMDA lake whose village straddles a cell edge. Only 40 HMDA links in the pilot are affected by this possibility.
- **Generic HMDA names stay PROPOSED.** "Nalla Kunta" and similar names exist several times per village, so they are never auto-accepted.
- **Identifiers come only from ACCEPTED links.** PROPOSED HMDA LakeIDs are visible only in `asset_source_link`.
- **There is no review UI yet.** Human decisions should set `decided_by` to a username; re-runs then leave them alone.
- **TG-C05-0116 was retired during development.** It came from an earlier iteration, before halo reconciliation, that treated an L34 polygon as an orphan. The row is kept for audit and is excluded by `valid_to IS NULL`.
