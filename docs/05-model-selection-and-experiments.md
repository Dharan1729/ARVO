# Deliverable 5 — Model Selection & Experimentation

**Rule followed:** no accuracy numbers are asserted for *our* problem. Published benchmark results are referenced by source only (they were obtained on different data, resolution, and geography and do not transfer). Anything we expect is labelled **[HYPOTHESIS]** with the experiment that tests it.

---

## 5.1 What is the detection objective, really?

Starting from D1 §1.3, the vision problem is **not** "classify land cover" and **not** "detect buildings". It is:

> *Given a protected geometry G and a sequence of observations, detect persistent, non-seasonal changes in surface state inside or adjacent to G that are of a type consistent with encroachment, and localise them as polygons with evidence.*

That implies three sub-problems with different physics and different best tools:

| Sub-problem | Typical signal | Spatial scale | Best evidence source |
|---|---|---|---|
| **SP1 Water-spread loss beyond seasonal norm** (fill, bunding, reclamation for agriculture) | water→soil/veg/built that does not return in wet season | 0.05–10+ ha | S2 + S1 time series (10–20 m) |
| **SP2 Surface conversion inside dry tank bed / FTL / buffer** (earth fill, levelling, plotting, roads, construction) | veg/soil → bare/fill → impervious/built | 0.01–5 ha | S2 for ≥ ~0.1 ha; high-res for smaller |
| **SP3 New structures** (sheds, walls, houses, compound walls, layouts) | object appearance | 10–500 m² per object | **High-res only** (≤ 1–2 m; ≤ 0.5 m for walls) |

### Recommended taxonomy [PROPOSED]

Land-surface states (per pixel, per date) — chosen because each is spectrally separable at 10 m *and* meaningful for encroachment reasoning:

| Code | State | Notes |
|---|---|---|
| W | Open water | incl. turbid water |
| WV | Aquatic/emergent vegetation, wet | water hyacinth, typha — common in Telangana tanks; spectrally vegetation, hydrologically water |
| V | Terrestrial vegetation (crop, grass, scrub, trees) | could split crop vs natural later |
| S | Bare soil / dry bed (natural) | seasonal exposure of tank bed |
| F | Fresh earth fill / disturbed ground / debris | bright, dry, often with tyre tracks at high-res; key encroachment precursor |
| I | Impervious / built-up / roofs / roads | |
| U | Unknown / masked | cloud, shadow, nodata |

Change events (alert classes) are **transitions with context**, e.g. `W→F inside FTL`, `S→I inside buffer`, `WV/S→V(crop) persisting across monsoon inside FTL` (agricultural encroachment), `V→I adjacent`. Structure-level classes (high-res tier): `new_building`, `new_wall/fence`, `new_road/layout`, `new_shed/temporary_structure`, `demolition`.

Why not simply "water / vegetation / bare / built"? Because (a) aquatic vegetation must not be treated as land (false "water loss" every winter), and (b) earth fill is the earliest and most actionable sign of urban encroachment and must not be merged with natural dry bed.

## 5.2 Physics constraints — what each resolution can detect

| GSD | Object/patch size reliably detectable (high contrast, good registration) [ESTIMATE, to verify] | Implication |
|---|---|---|
| 10 m (S2 VNIR) | ≥ ~3×3 pixels ≈ ≥ 900 m²–0.1 ha patches; linear features ≥ ~10 m wide | Detects fill/levelling of tank-bed areas, layouts with roads, clusters of buildings, agricultural ingress. **Cannot** detect a single house, wall, or shed reliably. |
| 20 m (S2 SWIR, S1) | ≥ ~0.4 ha | Water/land, moisture, broad conversion. |
| 3–4 m (PlanetScope) | individual large buildings, roads, plotted layouts | Mid-tier option for HMDA region. |
| ≤ 1 m (Cartosat-3 MX 1.1 m; PAN 0.28 m pan-sharpened; Pléiades Neo; WorldView) | individual houses, sheds, compound walls (PAN), vehicles, debris piles | Required for SP3 and for evidence officials can read visually. |

**Registration:** S2's multi-temporal co-registration is specified to sub-pixel level, but even 0.3–0.5 px misregistration creates false "change" along high-contrast edges (lake shorelines are exactly that). Mitigations: fixed per-asset grid, edge-buffer suppression (ignore 1-pixel shoreline band unless change persists), per-pair phase-correlation check (e.g. `arosics`), and object-level rather than pixel-level decisions.

**Minimum useful GSD (answering the brief):**
- For rural *agricultural* encroachment and large *fill* → **10 m is useful** [HYPOTHESIS H1].
- For urban *structures* inside FTL/buffer → **≤ 1 m needed**; 10 m only provides a "something is happening here" trigger [HYPOTHESIS H2].
- For *legal* demarcation → sub-metre ortho/drone + survey (outside product scope).

## 5.3 The core design question: post-classification comparison vs dedicated bitemporal CD vs hybrid

| Approach | How | Pros | Cons | Verdict for us |
|---|---|---|---|---|
| **A. Post-classification comparison (PCC)** — segment each date independently, diff masks | Semantic segmentation per image → from-to | Interpretable *from-to* classes; one model works on any date; reuses single-date labels (cheaper); handles N dates, not just 2 | Errors compound (p₁·p₂); misclassification noise appears as change; sensitive to radiometric/seasonal differences | **Good for Tier A on 10 m** when combined with temporal smoothing & persistence (errors that do not persist are filtered). |
| **B. Dedicated bitemporal change detection (Siamese / transformer CD)** | Model ingests (t₀, t₁) and predicts change mask directly | Learns to ignore nuisance change (illumination, season) if trained on it; best published results on high-res building CD benchmarks | Needs *paired change labels* (expensive); binary change unless semantic CD; two-date only; benchmarks are mostly high-res buildings, not 10 m multispectral | **Best fit for Tier B high-res** (structures). |
| **C. Time-series / trajectory methods** (harmonic models, break detection, SITS deep models) | Model the full temporal profile; detect breaks from expected seasonal behaviour | Natively handles seasonality — the #1 false-positive source for lakes; uses all observations; little or no labelling for statistical variants | Needs dense clean history (≥ 2–3 yrs); latency to confirm a break; statistical variants need tuning per region | **Core of Tier A** for SP1/SP2. |
| **D. Hybrid (recommended)** | C + A at 10 m for screening; B (+ structure segmentation) at high-res for verification; geospatial rules + human review on top | Each tool used where its physics and label economics fit | More components | **Recommended.** |

**Answer to Q1/Q2 of the brief:** neither "segment and diff" nor "bitemporal CD" alone is right. The hybrid is more reliable because (i) seasonality is handled by time-series modelling, not by hoping a two-date model learns it; (ii) change classes stay interpretable via per-date semantics; (iii) the expensive bitemporal model runs only on a small, pre-filtered set of high-res pairs where it is strongest.

## 5.4 Candidate architectures — comparison

Published benchmark claims below are qualitative ("reported state-of-the-art at publication on X") — see papers for numbers.

### 5.4.1 Per-date semantic segmentation (Tier A learned component; Tier B structure masks)

| Model | Why suitable | Input | Output | Training data need | Inference cost | Strengths | Weaknesses | Ops suitability |
|---|---|---|---|---|---|---|---|---|
| **U-Net** [Ronneberger 2015, arXiv:1505.04597] | Strong small-data baseline; preserves fine boundaries via skip connections | Any band count (adapt first conv) | Per-pixel classes | Low–moderate (hundreds of chips) | Low; CPU-feasible at 10 m | Simple, robust, fast; well understood by the team | Limited global context | **High** |
| **U-Net++** [Zhou 2018, arXiv:1807.10165] | Nested skips improve boundary detail | same | same | same | Moderate | Marginal gains on fine boundaries | More memory; gains not guaranteed | High |
| **DeepLabV3+** [Chen 2018, arXiv:1802.02611] | Atrous pyramid → multi-scale context (large lakes + small patches) | same | same | Moderate | Moderate | Good multi-scale | Coarser boundaries than U-Net at low res | High |
| **SegFormer** [Xie 2021, arXiv:2105.15203] | Efficient hierarchical transformer; good accuracy/compute trade-off | RGB-pretrained (adapt for MS) | same | Moderate; benefits from pretraining | Low–moderate (B0–B2) | Robust to domain shift in many reports; light decoder | Pretrained on RGB natural images; MS adaptation needed | High |
| **Mask2Former** [Cheng 2022, arXiv:2112.01527] | Unified semantic/instance/panoptic; instance masks of *buildings* at high-res | RGB high-res | Instance masks | High | High (GPU) | Instance-level structure counting | Heavy; overkill at 10 m | Tier B only, later |
| **U-TAE** [Garnot & Landrieu 2021, arXiv:2107.07933] | Segmentation of satellite image *time series* with temporal attention | S2 time series (T×C×H×W) | Per-pixel classes (e.g. crop / land state) | Moderate; time-series labels | Moderate | Uses temporal pattern; good for agri vs fallow | Fixed-length windows; more complex | Medium (Phase 2+) |
| **Geo-foundation model + light head**: Prithvi-EO-2.0 [arXiv:2412.02732], Clay, DOFA [arXiv:2403.15356], TerraMind | Pretrained on large multispectral/multitemporal EO corpora → fewer labels needed | HLS/S2 bands, multi-temporal (Prithvi) | Embeddings → seg/change head | **Low** (few hundred labels) — main appeal | Moderate–high (100M–600M params) | Label efficiency; multi-temporal native (Prithvi) | Heavy for statewide monthly; 30 m HLS pretraining for Prithvi; licence/version churn | Medium — use for **label-efficient experiments**, distil to small model for production |

Readily available priors (not models we train, but strong baselines/labels):
- **Dynamic World** (per-S2-image 10 m class probabilities incl. water, built, bare, crops, flooded vegetation; Brown et al. 2022, *Scientific Data*, doi:10.1038/s41597-022-01307-4). Delivered via Google Earth Engine; CC-BY 4.0. **Use as Phase-1 baseline and weak-label source**, not as production dependency (hosting/licensing of GEE for govt use must be checked).
- **JRC Global Surface Water** (Pekel et al. 2016, *Nature*, doi:10.1038/nature20584): 30 m monthly water history from Landsat → long-term seasonality prior and "max extent".
- **ESA WorldCover** 10 m (2020/2021) and **Open Buildings 2.5D Temporal** (annual building presence/height 2016–2023 from S2, CC-BY 4.0/ODbL; coverage across Global South — verify Telangana) ([Google Research](https://sites.research.google/gr/open-buildings/temporal), [EE catalog](https://developers.google.com/earth-engine/datasets/catalog/GOOGLE_Research_open-buildings-temporal_v1)) → built-up prior and a free annual "new building presence" signal to benchmark against.
- **AlphaEarth Foundations Satellite Embedding** (annual 64-d embeddings at 10 m, Earth Engine; [DeepMind blog 2025-07-30](https://deepmind.google/discover/blog/alphaearth-foundations-helps-map-our-planet-in-unprecedented-detail/)) → annual-scale change screening candidate (cosine distance between years) — annual cadence only, so a baseline/screening aid, not the monthly engine.

### 5.4.2 Bitemporal change detection (Tier B)

| Model | Why suitable | Input | Output | Training data | Inference | Strengths | Weaknesses | Ops |
|---|---|---|---|---|---|---|---|---|
| **FC-Siam-diff / FC-Siam-conc / FC-EF** [Daudt et al. 2018, arXiv:1810.08462] | Canonical Siamese CD baselines; work on S2 (OSCD) and high-res | Image pair | Binary change | Moderate | Very low | Tiny, fast, easy to train on MPS | Lower accuracy than modern models; binary | High (baseline) |
| **BIT** [Chen et al. 2021, arXiv:2103.00208] | Transformer tokens model bitemporal context efficiently | Pair (RGB high-res) | Binary change | Moderate–high | Low–moderate | Strong on LEVIR-CD-type building change at modest cost | Trained on building datasets (US/China) — domain gap | High |
| **ChangeFormer** [Bandara & Patel 2022, arXiv:2201.01293] | Hierarchical transformer Siamese encoder + MLP decoder | Pair | Binary change | High | Moderate | Strong reported results on LEVIR-CD, DSIFN | Heavier; data-hungry | Medium |
| **Changer** [Fang et al. 2023, arXiv:2209.08290] / **TinyCD** [Codegoni et al. 2023, arXiv:2207.13159] | Feature-interaction CD; TinyCD is very light | Pair | Binary change | Moderate | Very low (TinyCD) | Good accuracy/compute (TinyCD for edge/CPU) | Binary | High |
| **Semantic CD (from-to)**: e.g. models on SECOND dataset [Yang et al., arXiv:2010.05687] | Gives *what changed into what* | Pair | Change + LC maps at both dates | High (semantic pair labels) | Moderate | Interpretable classes | Labels expensive | Medium |
| **Single-temporal supervised CD — ChangeStar** [Zheng et al. ICCV 2021, arXiv:2108.07002] | Learns change from *unpaired single-date* labels (e.g. building masks) | Pair at inference | Change | **Low**: uses single-date building masks | Low–moderate | Solves label scarcity — we can train with building footprints only | Synthetic pairs ≠ real seasonal nuisance | **High** for bootstrapping |
| **Zero-shot CD — AnyChange** (Segment Any Change, Zheng et al. 2024, arXiv:2402.01188) | SAM-based, training-free change proposals | Pair | Change masks (class-agnostic) | **None** | High (SAM ViT) | Bootstraps labels; human-in-loop annotation accelerator | Many nuisance proposals; not production-grade alone | Medium (labelling tool) |

### 5.4.3 Object detection

YOLO-family/RT-DETR detectors for *new structure* boxes on high-res tiles are viable but boxes are less useful than masks for area-in-FTL computation. **Recommendation:** segmentation/CD masks → polygons; detectors only if counting structures becomes a requirement.

### 5.4.4 Time-series change (Tier A core)

| Method | Type | Labels | Notes |
|---|---|---|---|
| Per-asset **seasonal envelope** of water frequency (by calendar month, ≥ 3 yr) | Statistical | None | Directly answers "is this dryness expected now?" |
| **Harmonic regression + break detection** (CCDC-style [Zhu & Woodcock 2014, RSE], BFAST family) on MNDWI/NDVI/NDBI/S1 VV | Statistical | None (thresholds tuned on pilot) | Robust to seasonality; produces break date + magnitude |
| **Learned SITS classifier** (U-TAE, TSViT [arXiv:2301.04944], LightGBM on temporal features) | ML | Moderate | Phase 2 when labels exist |

## 5.5 Recommended approach

### Primary (P): *Hybrid, tiered, label-efficient*
1. **Tier A (statewide, 10–20 m, CPU):**
   - A-1 Water/land per observation: MNDWI/NDWI + S1 VV with locally adaptive thresholds (Otsu in asset AOI), then upgrade to a small **U-Net (EfficientNet-B0/ResNet-18 encoder) or SegFormer-B0** trained on 6-class taxonomy (W, WV, V, S, F, I) using Dynamic World + analyst labels.
   - A-2 Per-pixel temporal model: seasonal envelope + harmonic/break detection on indices.
   - A-3 Geospatial rules: governing geometry/buffer overlay, min mapping unit, persistence k≥2 and seasonal-phase test, shoreline edge suppression.
   - Output: candidate polygons with from-to class and confidence.
2. **Tier B (targeted, ≤ 1 m, GPU-on-demand):** for candidates above priority threshold (and for all urban FTL/buffer assets on a quarterly schedule if imagery budget allows) → bitemporal CD (**BIT or TinyCD** fine-tuned; bootstrap labels with **ChangeStar-style single-temporal training** on building masks and **AnyChange proposals** reviewed by analysts) + building segmentation (U-Net/SegFormer).
3. **Tier C:** human review; verified labels flow back.

### Alternative 1 (Alt-A): *Foundation-model-centred*
Prithvi-EO-2.0 (multi-temporal) with a change/segmentation head fine-tuned on pilot labels; distil to a small student for statewide inference. **When to prefer:** if experiments show it materially beats the primary at equal label budget (H5). Risk: compute and model churn.

### Alternative 2 (Alt-B): *Commercial-imagery-centred for HMDA region*
Monthly PlanetScope (3 m) or quarterly VHR for the ~3,000 HMDA lakes with a bitemporal CD model as the main engine. **When to prefer:** if department funds imagery and its priority is urban structures in notified lakes (likely if HYDRAA/HMDA is the sponsor).

## 5.6 Answers to the research questions in the brief

| # | Question | Answer (with status) |
|---|---|---|
| 1 | Segment each image and compare vs dedicated bitemporal? | Neither alone. Per-date semantics + temporal modelling at 10 m; bitemporal CD at high-res. (§5.3) |
| 2 | Is hybrid more reliable? | Expected yes — **[HYPOTHESIS H3]**: hybrid reduces false alerts per true alert vs PCC-only at equal recall. Tested in Exp-4. |
| 3 | Construction vs seasonal water change? | (a) Seasonal envelope per pixel/month; (b) require *surface-material* evidence (F/I/V-crop) not just "not water"; (c) persistence across a wet-season refill; (d) S1 for monsoon-season water; (e) WV class for aquatic vegetation. |
| 4 | Shadows, cloud, vegetation, seasonality, sensor diffs, misregistration? | SCL/cloud-probability masks + per-asset valid fraction; terrain/building shadow masks at high-res via sun geometry; harmonic seasonality; harmonise S2 processing baselines and S2A/B/C; fixed grids + co-registration QA + shoreline edge suppression; avoid cross-sensor direct differencing (compare *semantics*, not raw reflectance, across sensors). |
| 5 | Inside vs outside protected polygon? | Pure geometry: change polygon ∩ governing geometry / buffer ring / outer ring (e.g. 0–100 m); report area per zone; severity depends on zone. Account for boundary positional uncertainty by a *tolerance band* (e.g. ±1 pixel or stated georef RMSE) → "boundary-uncertain" flag. |
| 6 | Small structures at limited resolution? | Not from 10 m. Use 10 m as trigger, then high-res. Optionally super-resolution — **not** recommended for evidence (hallucination risk in legal contexts). |
| 7 | SAR + optical? | Yes for water extent (S1 VV low backscatter over calm water; wind/roughness and aquatic vegetation complicate) and for persistence of built-up (high VV). Fusion at *decision level* (per-date water probability from whichever sensor is valid) is simpler and more robust than feature-level fusion initially. |
| 8 | Historical baseline? | ≥ 3 years of S2 (2019–2022+) for seasonal envelope; Landsat/JRC GSW for long-term max extent; TGRAC WBS_1940→2023 statuses and 2022 satellite waterbody layer as reference states. Baseline is *rolling*, but alerts compare against a frozen "reference state at monitoring start" to prevent slow creep being absorbed. |
| 9 | Reduce FP and FN? | FP: persistence, seasonal envelope, edge suppression, min mapping unit, analyst feedback, per-reason dismissal analysis, alert budget. FN: S1 during cloud, lower threshold for provisional alerts in high-priority assets, periodic high-res sweeps of urban notified lakes, recall audits against independent sources (HYDRAA actions, complaints). |
| 10 | Interpretable evidence? | Before/after true-colour chips at the *same season*, change polygon overlay, time-series plot, boundary provenance, plain-language summary ("~1,400 m² of earth fill inside final-notified FTL first seen 2026-08-12, persisted in 3 observations"). No saliency maps as primary evidence — officials need imagery, not heatmaps. |

## 5.7 Training-data strategy

| Source | What it gives | Quality | Use |
|---|---|---|---|
| **TGRAC L29/L30 WBS_2011 & WBS_2023 statuses** (measured: see D2) | Waterbody-level labels "Live / Partially / Totally Encroached – Agriculture / Built-up" for ~38k polygons, plus "Disappeared" polygons | Unknown methodology & accuracy; asset-level not pixel-level. **Measured caveat:** 3,850 assets went encroached → Live between 2011 and 2023, against 3,399 Live → encroached, so agricultural statuses are often reversed (likely season/rainfall-dependent). Built-up statuses are nearly one-way (D2 §2.3a) | Stratification and candidate pools, not ground truth. Built-up transitions (e.g. 224 Live → Partially Built-up, 98 Live → Totally Built-up, 89 Partially → Totally Built-up) are the most reliable *known-change* pool for searching pixel-level change |
| **Jal Dharohar `waterbody_encroached`** (3,032 Yes of 64,055, measured) | Point-level encroachment flag (census 2018–19 enumeration) | Self-reported by enumerators; points only | Independent cross-check for asset-level labels |
| **Dynamic World / WorldCover / Open Buildings temporal** | Pixel-level weak labels for water, built, bare, crops | Global model errors; no "fill" class | Pre-training / weak labels; baseline comparison |
| **Analyst annotation** (QGIS/Label Studio/CVAT on S2 + Google/Bing/Esri basemaps for *visual reference only* — licence permitting) | Pixel/polygon change labels with from-to class | High; costly | Core eval set + fine-tuning |
| **AnyChange / SAM-assisted annotation** at high-res | Fast polygon proposals | Needs review | Accelerate Tier B labels |
| **Pilot review outcomes** | Real operational labels (incl. hard negatives: seasonal, authorised works) | Highest relevance | Continuous improvement |

### Labelling requirements (initial pilot) [ESTIMATE]
- **Tier A eval set:** ~300–500 assets stratified by region (urban/peri-urban/rural), size class, and TGRAC status transition; each with analyst-labelled change polygons (or "no change") for 2–3 reference periods. Effort estimate: 1 analyst-month (to be refined after a 20-asset timing study).
- **Tier B:** ~500–1,000 high-res chip pairs (512×512) with change masks, bootstrapped via ChangeStar-style synthetic pairs + AnyChange proposals.
- Labelling guide with explicit definitions of W/WV/V/S/F/I and change classes; double-label 10 % for inter-annotator agreement (κ).

## 5.8 Evaluation metrics

| Level | Metric | Why |
|---|---|---|
| Pixel (Tier A/B) | Precision, recall, F1, IoU for change class; per-class IoU for taxonomy | Standard; comparable to literature |
| Object/event | Event-level precision/recall with IoU ≥ 0.25 matching; area-weighted recall | Alerts are events, not pixels |
| Temporal | Detection latency (first-evidence → alert), revert rate | Monthly operation |
| Operational | False alerts per 100 assets per month; precision@k per district; reviewer minutes per true alert | Field capacity is the binding constraint |
| Robustness | Performance by season, region, size class, sensor | Find failure modes |
| Calibration | Reliability diagram / ECE of confidence | Confidence must mean something to users |

Evaluation protocol: **spatially blocked splits** (by mandal/district) to avoid spatial leakage; temporal hold-out (train ≤ 2023, test 2024–2026).

## 5.9 Experimental plan (start small, expand after validation)

| Exp | Question | Setup | Data | Compute | Exit criterion |
|---|---|---|---|---|---|
| **Exp-0** Data reality check | Can we get clean, aligned time series per asset? | 3 AOIs × 2019–2026 S2 + S1 clips on fixed grids | Public | Laptop | Usable-observation counts per month measured (done for S2 — see D2 §2.6); registration error < 0.5 px median |
| **Exp-1** Index baseline | How well do MNDWI/NDWI thresholds + seasonal envelope detect water-spread loss? | 50 assets, analyst-labelled water extent on 10 dates | Public + labels | Laptop CPU | Water mask IoU measured per season; error modes catalogued |
| **Exp-2** Learned per-date segmentation | Does a small U-Net/SegFormer-B0 on 6-class taxonomy beat Dynamic World & indices? | Train on ~2–5k labelled 128×128 chips | Analyst + DW weak labels | **M4 MPS** | Per-class IoU vs baselines; esp. F (fill) and WV |
| **Exp-3** Temporal change (Tier A) | Recall/precision on known change events | Envelope + harmonic break + rules on 300–500 eval assets incl. TGRAC 2011→2023 transitions | Above | CPU | Event P/R and false alerts per 100 assets/month measured; thresholds chosen for target alert budget |
| **Exp-4** PCC-only vs Hybrid | H3 | Same eval set, both pipelines | Above | CPU | ΔFalse alerts at matched recall |
| **Exp-5** Tier B bitemporal | Can BIT/TinyCD fine-tuned detect new structures in Telangana high-res? | 20–50 urban lakes, Cartosat-3 (if obtainable) or commercial archive pairs | Govt/commercial | Cloud GPU (hours) or M4 for TinyCD | Object-level P/R on new structures |
| **Exp-6** Foundation model (Alt-A) | H5: does Prithvi/Clay/DOFA reduce labels needed? | Fine-tune with 10/25/50/100 % labels | Exp-2/3 labels | Cloud GPU | Learning curves vs primary |
| **Exp-7** SAR contribution | H4: S1 improves monsoon coverage & recall | Ablation with/without S1 | Public | CPU | Coverage gain (asset-months observed) and recall Δ in Jun–Sep |

Hypotheses register:
- **H1** 10 m S2 time series detect agricultural ingress & fill ≥ 0.1 ha with useful precision.
- **H2** Single structures < 200 m² are not reliably detectable at 10 m.
- **H3** Hybrid < PCC in false alerts at equal recall.
- **H4** Adding S1 increases asset-month observation coverage in monsoon by a material margin (measured cloud stats suggest large gaps Jun–Sep; see D2 §2.6).
- **H5** Foundation models reduce label requirement by ≥ 2× for equal performance (to be tested, not assumed).

## 5.10 Inference cost (order-of-magnitude, to be measured in Exp-3/5) [ESTIMATE]

| Stage | Per unit | Statewide monthly |
|---|---|---|
| Tier A indices/rules | ms per asset-observation on CPU | ~38k assets × ~6 obs/month → ~10⁵–10⁶ asset-obs; CPU-hours range |
| Tier A small segmentation (U-Net-B0 on 10 m clips) | ~10–50 ms per 256² chip on CPU/ONNX; faster on GPU | Tens of CPU-hours or < 1 GPU-hour |
| Tier B BIT/TinyCD on 0.5–1 m chips | ~10–100 ms per 512² pair on GPU | Depends on #alerts escalated (tens–hundreds/month) → minutes |
| Foundation model (300M–600M) | 10–100× small-model cost | Only for experiments or distillation |

## 5.11 Local (Apple M4, 24 GB) vs cloud GPU

| Workload | M4 (MPS) | Cloud GPU |
|---|---|---|
| Data prep: STAC search, COG windowed reads, rasterio/GDAL, GeoPandas, PostGIS (Docker) | **Yes** (CPU-bound, 1 TB SSD sufficient for pilot clips) | Not needed |
| Index pipelines, harmonic models, rules | **Yes** | Not needed |
| Train U-Net/SegFormer-B0/B2, TinyCD, FC-Siam on 10 m or 0.5 m chips (batch 8–32 @ 256–512²) | **Yes** — PyTorch MPS supports these architectures; set `PYTORCH_ENABLE_MPS_FALLBACK=1` for unsupported ops; expect slower than an RTX 4060 Ti for conv nets, but unified memory allows larger batches than 16 GB VRAM | Optional for speed |
| BIT/ChangeFormer full training on 1000s of high-res pairs | Feasible but slow | **Justified** when iteration speed matters |
| Foundation model fine-tuning (Prithvi 300M/600M multi-temporal) | Marginal (memory OK for small batches; MPS op coverage risk) | **Justified** |
| Hyperparameter sweeps / k-fold spatial CV | Slow | **Justified** |
| Statewide production inference | N/A | CPU nodes for Tier A; on-demand GPU for Tier B |

**Cost-conscious policy:** develop and run Exp-0..4 locally; rent a single-GPU instance (spot/on-demand, per-hour billing) only for Exp-5/6 and sweeps; cap budget per experiment; containerise (Docker, `linux/amd64` + CUDA image) so the same code moves from MPS to CUDA with a device flag. Keep your RTX 4060 Ti workstation (if accessible) as the intermediate step before cloud.

Tooling: PyTorch + `segmentation-models-pytorch` (U-Net/U-Net++/DeepLabV3+ with EfficientNet/ResNet encoders); HuggingFace `transformers` (SegFormer); **TorchGeo** (datasets/samplers/geo-aware splits; includes OSCD); **Open-CD** (MMSegmentation-based CD zoo: BIT, ChangeFormer, Changer, TinyCD, SNUNet); **TerraTorch** (Prithvi fine-tuning); ONNX Runtime for CPU inference.

## 5.12 Expected limitations (state honestly in submission)
- Free imagery cannot see individual small structures; urban encroachment detection depends on access to high-res imagery.
- Monsoon cloud cover leaves weeks-to-months without clean optical observations (measured, D2 §2.6); S1 mitigates water-extent but not structure detection.
- Boundary uncertainty (mapped polygons ≠ legal FTL; scanned FTL maps need georeferencing) can dominate "inside/outside" decisions near edges.
- Labels from TGRAC statuses are of unknown methodology; must be validated before being treated as ground truth.
- Agricultural use of tank beds during dry season may be customary/tolerated in some areas — whether it is "encroachment" is a policy decision; the system must make it configurable.
