# Deliverable 2 — Data-Source Assessment

Method: every source was inspected directly (REST endpoints queried, files downloaded, portals parsed). Numbers marked *(measured)* come from `research/` scripts run on 2026-11-06; raw outputs in `research/outputs/`. Access tags: **D** downloadable · **Q** programmatically queryable · **UI** viewable only through a web UI · **R** restricted / on request · **G** requires government permission/data-sharing.

---

## 2.1 Master table

| Source | Data available | Geography | Format / API | Resolution / scale | Historical coverage | Access / licensing | Limitations |
|---|---|---|---|---|---|---|---|
| **TGRAC Tank Information System** (MapServer, 51 layers) | Waterbody polygons with status (L28 = L29, identical: 37,892), Disappeared (L30: 662 = subset of L29 with 2023 status "Totally Encroached – Built-up"), Satellite 2022 waterbodies (L31: 32,138), SOI waterbodies (L32: 28,775), Tank/irrigation polygons (L34: 38,079), Reservoirs (L35: 80), geotagged waterbody points (L25: 45,561), drainage, canals (8,654), command areas, admin boundaries (villages 10,926) *(measured)* | Statewide (34 district names in L29) | **Q/D**: ArcGIS REST 10.22, `query` returns Esri JSON; maxRecordCount 1000; **no statistics, no pagination, no GeoJSON** → OID-range paging (implemented) | Unstated; vertex density suggests ~1:10k–1:50k digitisation | Status fields WBS_1940/1970/2011/2023 (many 1940/1970 blank) | **No licence or description published** on any layer (copyright empty) → reuse terms **unknown**; assume research use only until TGRAC permission | Methodology/accuracy undocumented; whitespace-as-null; some geometries invalid (see 2.4); TIS L8 *Mandal Boundary* returns **no geometry** (632 null) *(measured)*; not a legal boundary |
| **TGRAC TIS Query service** | `Waterbodies_SOI_Satellite_Revenue` & `TS-WB_Final2` (37,778 each), admin layers *(measured)* | Statewide | Q/D (same server) | — | — | Same as above | 114 fewer records than L28/L29 — version drift between services *(measured)* |
| **TGIIC BaseLayers** (TGRAC-hosted) | L14 Lakes/Ponds/Tanks (36,580), L15 Rivers (1,891), L16 Reservoirs (57); admin, roads (71,826), power network *(measured)* | Statewide | Q/D (WKID 4326) | Unstated | Unstated (single epoch) | No licence; copyright field = "t" | Independent from TIS? — partially (see 2.4 overlap) ; built for industrial planning (TGIIC), not water governance |
| **HMDA Lakes portal** | 2,980 lakes listed (2,952 unique LakeIDs) with district/mandal/village, name, LakeID, preliminary notification date (all), final notification date (1,352), links to FTL map, cadastral map, and survey-nos/area-affected (1,362) *(measured)* | HMDA region: Rangareddy 891, Medchal-Malkajgiri 527, Medak 500, Sangareddy 496, Siddipet 300, Yadadri-Bhongiri 237, Hyderabad 27 *(measured)* | **UI** (ASP.NET WebForms); list is scrapeable; documents via postback → redirect to `/hmdalake/{LakeID}_{Name}_{TYPE}.pdf` | Cadastral PDF tested: **single raster image (5004 px wide), no text layer, not georeferenced** *(measured)* | Prelim notifications 2014–2026; final notifications mostly 2024–2025 (533 + 533) *(measured)* | Public viewing; no API, no licence statement | FTL/buffer **not machine-readable** → require georeferencing (control points from village maps) or official vectors (**G**); only HMDA area (~3k of ~38k+ waterbodies) |
| **Jal Dharohar / 1st Waterbody Census (2018–19)** via OpenCity mirror of India-WRIS | 64,055 Telangana waterbody **points** with type, ownership, use, nature, encroached flag, khasra no., water-spread area, enumeration date *(measured)* | Statewide (31 census-era districts) | **D**: KML (2 parts, ~60 MB each) | Point (enumerator GPS) | Enumeration dates mostly 2020-06; range 2010–2021 *(measured)* | OpenCity lists "Other (Public Domain)"; origin MoJS / India-WRIS | **Points only, no boundaries**; encroached flag self-reported (3,032 Yes = 4.7 %); type codes inferred from census schedule order (verify); already 5+ years old |
| **India-WRIS** | National water-resources WebGIS (~95 layers incl. waterbodies), census module | National | UI + some tabular/Excel downloads | Varies (1:50k typical) | Varies | Free viewing; downloads mainly tabular ([CWC](https://cwc.gov.in/en/water-resources-information-system-wris)) | Waterbody polygons not confirmed downloadable; census map download reported disabled (2023, [DataMeet](https://groups.google.com/g/datameet/c/zxCzf0sKF6c)) |
| **Bhuvan (NRSC)** | Thematic layers (LULC 1:50k cycles; 1:10k LULC 2009–11 per NRSC), Telangana Water Resources Information System (TWRIS) app, imagery basemaps | National | **UI/WMS**; LULC 1:50k shapefile download after approval under NGP-2022 ([Bhuvan Apr 2026](https://bhuvan.nrsc.gov.in/updates/bhuvan_apr2026.html)) | 1:50k / 1:10k | 2005–06, 2011–12, 2015–16 (LULC) | Mixed; historically view-only; approval-based downloads | Not current enough for monthly change; TWRIS waterbody data appears to be an Irrigation-dept app (**G**) |
| **Bhoonidhi (NRSC)** | Indian EO archive: Resourcesat (LISS-III/IV, AWiFS), Cartosat-2/3, NISAR S-band, foreign open data | National/global | Web portal + ordering; API for some open data | Cartosat-3 PAN 0.28 m / MX 1.1 m (per NRSC product doc); LISS-IV 5.8 m; LISS-III 23.5 m | Cartosat-2 series from 2007; Cartosat-3 from 2019/20 | Open: LISS-III, AWiFS, some Cartosat-3 archive per 2024 policy deck; **finer than 5 m priced via NSIL** for non-govt; "free for Government users" per NRSC newsletter ([refs](references.md)) | Licence restricts redistribution; ordering lead times; confirm govt-entity terms for the department |
| **Copernicus Sentinel-2** | 13-band MSI; L1C TOA, L2A BOA | Global | **D/Q**: CDSE (STAC, OData, openEO, Sentinel Hub); AWS Earth Search STAC + COGs (used here) | 10/20/60 m | 2015→; consistent C1 reprocessing | Free & open | Cloud: **Jul–Sep near-zero clear observations** *(measured, 2.6)*; S2B geolocation issue notice (Nov 2026) on CDSE |
| **Copernicus Sentinel-1** | C-band SAR GRD/SLC | Global | D/Q: CDSE; Earth Search `sentinel-1-grd`; Planetary Computer RTC | IW ~20 m (5×20 m single-look) | 2014→; S1B failed 23 Dec 2021; S1C data since Jan 2025 ([CDSE](https://dataspace.copernicus.eu/data-collections/copernicus-sentinel-missions/sentinel-1)) | Free & open | Speckle; wind roughening & aquatic vegetation confound water; poor for small buildings |
| **Landsat 5/7/8/9** | 30 m multispectral (15 m pan) | Global | D/Q: USGS, Earth Search `landsat-c2-l2` | 30 m | 1984→ | Public domain | Too coarse for small changes; excellent for long-term history |
| **NISAR** | L-band (NASA) & S-band (ISRO) SAR | Global | L-band via ASF DAAC/Earthdata; S-band via Bhoonidhi | ~3–10 m class (mode-dependent) | Science ops 2025→; L-band public from Jul 2026 ([ASF](https://asf.alaska.edu/notices/nisar-l-band-data-now-publicly-available/)) | L-band free; S-band terms to confirm | New mission — processing tooling maturing |
| **JRC Global Surface Water** | Monthly water history, occurrence, max extent | Global | D (GEE, tiles) | 30 m | 1984–2021+ | Open | 30 m; not current-month |
| **Dynamic World** | Per-S2-image 9-class probabilities | Global | GEE | 10 m | 2015→ | CC-BY 4.0 | GEE dependency; global-model errors |
| **Open Buildings 2.5D Temporal** | Annual building presence/height | Global South (verify India) | GEE | 4 m effective | 2016–2023 | CC-BY 4.0 / ODbL | Annual; not monthly; no polygons |
| **Commercial VHR** (Maxar/Vantor, Airbus Pléiades/Pléiades Neo, Planet SkySat/PlanetScope) | 0.3–0.5 m (Maxar, Pléiades Neo), 0.5–0.7 m (SkySat), ~3 m daily (PlanetScope) | Global | Provider APIs / aggregators (UP42, SkyWatch) | ≤ 1 m | Archives 2000s→ | Priced; quotes; licence per user | Cost; minimum orders (e.g. 25 km² on aggregators) |
| **Cadastral / govt land (Bhu Bharati, CCLA)** | Village maps by survey number; RoR land class | Statewide (~96 % village maps digitised per 2024 DILRMP progress doc) | **UI** per survey number; no bulk/API found | 1:4k–1:8k village maps (typical; verify) | Historical sethwar/tippon | **G** — bulk access requires Revenue dept | Georeferencing quality varies; ongoing resurvey (drone pilot) |
| **TGRAC admin boundaries** (TIS L5/L10, TIS_Query L1–L3, BaseLayers L2–L4) | District 33, Mandal 589–632, Village 10,926–10,932 *(measured)* | Statewide | Q/D | — | — | No licence | Different mandal counts across services (589 vs 632) → different vintages |

## 2.2 Asset-registry attribute availability (what each source can contribute)

| Attribute needed | TGRAC L29/L28 | TGRAC L34 | BaseLayers L14 | HMDA portal | Jal Dharohar | Govt (on request) |
|---|---|---|---|---|---|---|
| Unique ID | FID (service-local, not stable) | OBJECTID, `T_No`, `DMV_T` | OBJECTID | **LakeID** | **unique_id** | Irrigation tank codes |
| Name | `WB_Name` (often blank) | `TANK_N` | ? | Name | — (village only) | ✓ |
| District/mandal/village | ✓ (+ 2011 village code `vlgcd11`, DMV codes) | ✓ (pre-2016 district names, 12 values) | spatial join | ✓ | ✓ | ✓ |
| Category | `WBC` (e.g. Other Tanks), `Class` | `T_TYPE` | — | — | type code | ✓ |
| Polygon boundary | ✓ (mapped) | ✓ (mapped) | ✓ | ✗ (scan) | ✗ | ✓ |
| Area | `WBA_Acres`, `WBA_SqKm` | `Water_Spre` | geometry | in PDFs | `water_spread_area` | ✓ |
| FTL boundary | ✗ | ✗ | ✗ | **scanned map** | ✗ | **G** |
| Buffer boundary | ✗ | ✗ | ✗ | scanned (1,362 lakes) | ✗ | **G** |
| Survey numbers | `Base_Syno` (often blank) | — | — | in PDFs | `khasra_number` (98.5 % filled) | ✓ |
| Notification / legal status | ✗ | ✗ | ✗ | **prelim/final dates** | ✗ | ✓ |
| Encroachment status | **WBS_2011, WBS_2023** | — | — | — | `waterbody_encroached` | — |
| Provenance/update date | ✗ (no metadata) | `img_tanks_2020` hint | ✗ | notification dates | enumeration date | ✓ |

**Conclusion:** no single source suffices. TGRAC gives the best statewide *mapped* geometry and a unique status history; HMDA gives the only *legal* reference (but as images, HMDA region only); Jal Dharohar gives an independent statewide point inventory with ownership; the government holds the decisive layers (FTL vectors, govt parcels).

## 2.3 Measured findings on TGRAC Layer 29 (Waterbodies Status)

From `research/outputs/quality_summary.md` *(measured)*:

| WBS_2023 status | Count | % |
|---|---|---|
| Live | 24,419 | 64.4 |
| Totally Encroached – Agriculture | 8,033 | 21.2 |
| Partially Encroached – Agriculture | 3,764 | 9.9 |
| Partially Encroached – Built-up | 803 | 2.1 |
| Totally Encroached – Built-up | 662 | 1.7 |
| Totally Encroached – Reservoir | 211 | 0.6 |
| **Total** | **37,892** | |

`Admin` zone tag: blank 34,280 · HMDA 2,719 · ORR 492 · GHMC 401.

Interpretation:
- **Agricultural encroachment dominates statewide (≈ 31 %)**; built-up is ≈ 4 % but concentrated in HMDA/ORR/GHMC (see Admin × status table in the quality report). This directly supports the two-regime framing (D1 §1.5) and the tiered sensing design (D4).
- The 2011→2023 transition matrix (quality report §3a) yields thousands of assets with a recorded status change — a ready-made **stratification frame for evaluation**, though not pixel labels.
- **[UNKNOWN]** how TGRAC derived these statuses (imagery source, interpretation protocol, accuracy). Must be asked before using as ground truth.

### 2.3a Critical reading of the status labels *(measured)*

**2011 → 2023 transition matrix** (rows 2011, columns 2023; L29):

| 2011 \ 2023 | Live | Part. Agri | Part. Built | Tot. Agri | Tot. Built | Tot. Reservoir |
|---|---|---|---|---|---|---|
| Live | 20,569 | 1,257 | 224 | 1,736 | 98 | 84 |
| Part. Agri | 1,843 | 1,815 | 28 | 2,030 | 5 | 0 |
| Part. Built | 25 | 20 | 378 | 13 | 89 | 0 |
| Tot. Agri | 1,981 | 672 | 173 | 4,246 | 100 | 11 |
| Tot. Built | 1 | 0 | 0 | 1 | 370 | 0 |
| Tot. Reservoir | 0 | 0 | 0 | 7 | 0 | 116 |

- **3,399** waterbodies went Live → encroached, but **3,850** went encroached → Live. *Agricultural* "encroachment" is frequently **reversed**. That is consistent with labels that partly reflect water presence in the observed season or year (a dry year shows a cultivated tank bed; a wet year shows a full tank), not necessarily occupation.
- **Built-up status is nearly one-way:** only 60 of ~897 built-up statuses in 2011 are not built-up in 2023. Built-up is the more reliable signal.
- **Design implications:** (1) agricultural ingress must be judged over several seasons (the persistence/seasonal logic in D4 §4.9), not from one image; (2) TGRAC labels are suitable as *stratification* and as *candidate pools*, not as pixel ground truth; (3) ask TGRAC which season/imagery each epoch used.
- `WBS_1940` and `WBS_1970` are **100 % blank**, so the historical depth is effectively 2011 and 2023 only. `WBCP` (values *Before 1940s / 1940s–1970s / 1970s–2011 / 2011–2023*) appears to record the period in which the waterbody first appears in the reference maps [ASSUMPTION — confirm with TGRAC].
- Encroachment share varies strongly by district: Hyderabad 82 %, Hanumakonda 59 %, Jangoan 57 %, Medchal-Malkajgiri 54 %, versus Nagarkurnool 10 % and Vikarabad 12 % (quality report §3c). Possible causes are real differences, interpreter differences, or seasonal timing; this needs checking.

## 2.4 Measured geometry quality and cross-source agreement

From `research/outputs/quality_summary.md` *(measured)*:

**Layer identity:**
- L28 *SOI_Satellite_Revenue* and L29 *Waterbodies Status* are **the same dataset**: 37,892/37,892 byte-identical geometries.
- L30 *Disappeared* (662) is **exactly the subset of L29 with WBS_2023 = "Totally Encroached – Built-up"** (IoU = 1.0 for all 662; only coordinate precision differs). It is a filtered view, not an independent historical record. Its "historical" value is limited to the WBCP period and the 2011 status.
- TIS_Query `TS-WB_Final2` (37,778) is a near-copy of L29: 95.8 % IoU ≥ 0.9; 114 fewer features.

**Validity:** invalid geometries are rare (L29: 26; L34: 33 + 3 null; SOI: 28). Exact duplicate geometries: L29 38, L34 32. Repairable with `make_valid`, and should be logged.

**Size distribution (L29):** median 3.7 ha; 10th percentile 0.85 ha; 90th percentile 22 ha; 1,411 polygons (3.7 %) under 0.5 ha; 8,776 (23.2 %) ≥ 10 ha (the 30 m buffer class). → **About 96 % of mapped waterbodies are ≥ 0.5 ha (≥ 50 S2 pixels)**, so Sentinel-2 can resolve the waterbody itself. The *encroachments* within them are much smaller.

**Cross-source boundary agreement** (best IoU of each L29 polygon against the other layer):

| Compared with | IoU ≥ 0.9 | 0.5–0.9 | 0–0.5 | No overlap | Median IoU |
|---|---|---|---|---|---|
| TIS L34 Water Bodies/Tank | 7.9 % | 31.7 % | 40.8 % | 19.7 % | 0.40 |
| BaseLayers L14 Lakes/Ponds/Tanks | 11.7 % | 43.1 % | 24.8 % | 20.5 % | 0.54 |
| TIS L32 Survey of India | 18.1 % | 19.6 % | 33.8 % | 28.6 % | 0.36 |
| TIS L31 Satellite 2022 | 16.8 % | 42.1 % | 22.0 % | 19.1 % | 0.58 |

Reverse: 7,222 L34 tanks (19 %), 2,978 BaseLayers polygons (8 %) and 1,551 SOI polygons (5 %) do not overlap any L29 polygon.
Geotagged points (L25, 45,561, mostly Irrigation project tanks such as Kaleshwaram and SRSP): **only 50.9 % fall inside an L29 polygon.**

**What this means:**
1. **"The boundary" of a waterbody is not well defined across government sources.** The typical agreement between two official layers is IoU ≈ 0.4–0.6. Some differences are definitional (full-tank outline vs water spread on one date vs SOI toposheet epoch), some are digitisation and vintage. Any "inside/outside" alert near an edge is therefore uncertain unless it uses a *legal* boundary. This is the strongest argument for typed boundaries plus a governing geometry (D6), and for a boundary-uncertainty band in zone classification (D5 §5.6 Q5).
2. Reconciliation can't be a simple spatial merge. Matching needs IoU, containment, name and village matching, and human review for the ~25–40 % of pairs in the ambiguous band.
3. A union of sources should be used for **coverage** (assets missed by L29 still exist in L34/BaseLayers), while a single governing geometry is used for **alerting**.

**Other observations:**
- L34 uses **pre-2016 district names** (12 distinct, e.g. MEDAK, MAHABUBNAGAR), is 70 % unnamed (`TANK_N` blank), and has `img_tanks_2020` notes (e.g. "no tank in image" on 256 features), which suggests a 2020 imagery review.
- TIS L8 *Mandal Boundary* is served **without geometry** (all 632 null); use TIS_Query L1 or BaseLayers L3, which have different mandal counts (632 vs 589, different vintages).

## 2.5 Jal Dharohar census (Telangana extract) *(measured)*
64,055 points: Pond 27,003; water-conservation/percolation/check dam 19,239; Tank 16,292; Other 1,121; Lake 289; Reservoir 111 (type-code mapping inferred from census schedule order; verify). Ownership: State WRD/Irrigation 36,114; Panchayat 11,338; Individual 10,648; other government 3,440; municipal 438. **Encroached = Yes: 3,032 (4.7 %)**, of which State Irrigation 1,665 and Panchayat 1,097. Compare TGRAC's 35.6 % encroached in 2023: the two definitions clearly differ (enumerator-reported vs. imagery-interpreted, point vs. polygon, different dates). This is a reminder that "encroachment" figures depend on definition.

## 2.6 Measured Sentinel-2 observation cadence (Exp-0)

From `research/outputs/s2_availability_summary.md` *(measured)*: Earth Search `sentinel-2-c1-l2a`, three ~3×3 km AOIs (urban Durgam Cheruvu, peri-urban Ameenpur, rural Mahabubnagar). A date is **usable** if ≥ 90 % of AOI pixels are clear in the L2A Scene Classification Layer.

**Usable observations per calendar month (mean of 2023–2025):**

| Month | Jan | Feb | Mar | Apr | May | Jun | Jul | Aug | Sep | Oct | Nov | Dec |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Acquisitions | 6.0 | 6.0 | 6.3 | 6.7 | 6.3 | 6.7 | 7.0 | 6.7 | 5.7 | 6.7 | 6.7 | 6.3 |
| Usable — urban | 4.3 | 5.7 | 5.7 | 5.0 | 3.3 | 1.7 | **0** | **0** | 0.3 | 1.3 | 3.3 | 3.3 |
| Usable — peri-urban | 4.7 | 5.7 | 6.0 | 6.0 | 3.3 | 1.3 | **0** | **0** | 0.3 | 1.7 | 3.7 | 3.3 |
| Usable — rural | 4.3 | 6.0 | 5.0 | 5.0 | 3.7 | 1.3 | **0** | 0.7 | 0.3 | 1.7 | 3.7 | 2.7 |

**Calendar months with zero usable observations, 2023–2025:** urban 11, peri-urban 9, rural 8 of 36 — all in Jun–Nov, mostly Jul–Sep.

**Scene-level vs AOI-level cloud** (693 AOI-dates): scene cloud < 20 % and AOI usable agree in 90 % of cases; 36 usable AOI-dates would be wrongly discarded and 35 cloudy AOI-dates wrongly accepted by a scene-level filter → per-asset masking is required (FR-I5).

**Mirror gap note:** Earth Search's Collection-1 archive returned only 6 dates in 2022 and partial 2017–2018 for these AOIs, versus ~72/yr otherwise; this reflects that mirror's reprocessing coverage, not the satellite record. Production must query CDSE as the authoritative catalogue and verify completeness per tile.

**Implications:**
1. A strict "monthly optical observation" is **not achievable in Jul–Sep** in any of the three regimes. Monthly alerts in monsoon must rely on **Sentinel-1** (water extent) and carry "no optical observation" status explicitly (FR-C9).
2. Monsoon is also when tanks fill — the most informative period for water-spread encroachment. Pairing post-monsoon (Oct–Nov) optical with in-monsoon SAR is the practical design.
3. Dry season (Jan–Apr) has 4–6 usable observations/month → persistence rules (k ≥ 2 within a month) are feasible then.

## 2.7 Access summary

| Category | Sources |
|---|---|
| **Downloadable now** | Sentinel-1/2, Landsat, JRC GSW, Jal Dharohar KML, TGRAC TIS/BaseLayers (technically; licence unknown), HMDA lake list & scanned PDFs |
| **Queryable (API)** | TGRAC ArcGIS REST, STAC (CDSE, Earth Search), GEE products (Dynamic World, Open Buildings temporal, AlphaEarth) |
| **UI-only** | HMDA document retrieval (postback), Bhu Bharati village maps, India-WRIS maps, Bhuvan thematic WMS |
| **Restricted / priced** | Cartosat-3 & LISS-IV for non-government users (NSIL), commercial VHR |
| **Requires government permission** | FTL/buffer vectors (HMDA/Irrigation/HYDRAA), govt land parcels (Revenue/CCLA), TWRIS irrigation-tank database, building permissions, reuse licence for TGRAC data |

## 2.8 Coverage-gap estimate
- **Mapped waterbodies:** ~36–38k polygons statewide across TGRAC/BaseLayers vs 64,055 census points. The census includes many small ponds/check dams (Pond 27,003; water-conservation structures 19,239) that may not be in TGRAC polygons → TGRAC likely covers most *tanks/lakes* but not all small ponds (reconciliation in quality report §8 quantifies point-in-polygon overlap).
- **Legal boundaries (FTL):** publicly available (as scans) for **≤ 2,980 HMDA-area lakes** ≈ **< 8 % of TGRAC-mapped waterbodies**; finals for 1,352. Outside HMDA: none found publicly.
- **Government land:** **~0 % publicly bulk-available.**
