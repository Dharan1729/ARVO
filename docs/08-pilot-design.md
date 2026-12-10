# Deliverable 8 — Pilot Design

**Premise:** no department has agreed to provide data or participate. The pilot is therefore designed in **two stages**: a *retrospective technical pilot* that can run entirely on public data, and a *prospective operational pilot* that requires a department partner. Stage 1 de-risks the technology and produces the evidence needed to secure Stage 2.

---

## 8.1 Pilot objectives

| # | Objective | Stage |
|---|---|---|
| O1 | Establish whether Tier A (free 10–20 m imagery) detects the change types that matter, at what minimum size, with what false-alert rate | 1 |
| O2 | Measure realistic observation cadence and "no-observation" months per asset | 1 (S2 already measured — D2 §2.6) |
| O3 | Quantify boundary uncertainty effects (mapped vs FTL) on inside/outside decisions | 1 |
| O4 | Measure the value of high-res verification (Tier B) on urban lakes | 1 (archive) / 2 (tasking) |
| O5 | Test whether officials can triage alerts quickly from evidence alone and whether alerts lead to action | 2 |
| O6 | Measure cost per monitored asset and per actionable alert | 1 + 2 |

## 8.2 Geography selection

**Selection criteria** (stratified, not convenience):
1. **Contrast of regimes:** urban core / peri-urban (HMDA, FTL notified) / rural tank cascades.
2. **Reference data richness:** availability of HMDA FTL PDFs (final notification), TGRAC status transitions 2011→2023, Jal Dharohar encroached flags, and known enforcement cases (HYDRAA actions, NGT cases) for recall testing.
3. **Event likelihood:** enough real changes within the evaluation window to measure recall (peri-urban growth corridors).
4. **Observation conditions:** include at least one area with heavy monsoon cloud to test S1.
5. **Manageable size:** small enough to label exhaustively.

**Proposed pilot set (≈ 60–100 waterbodies) [PROPOSED — to be confirmed with partner]:**

| Stratum | Candidate area | # waterbodies | Why |
|---|---|---|---|
| U — Urban core | GHMC area lakes with HYDRAA activity (e.g. around Madhapur/Gachibowli — Durgam Cheruvu-type cases) | 15–20 | High-value, structure-type encroachment; public enforcement record usable as ground truth; tests Tier B |
| P — Peri-urban | Ameenpur / Sangareddy–Patancheru corridor (inside HMDA, NGT OA 156/2016 history, FTL coordinates referenced in NGT status report) and/or Medchal–Shamirpet (many L29 records with ORR/HMDA tags) | 25–40 | Active fill & layout conversion; FTL PDFs exist; the most likely stratum for real *new* events |
| R — Rural | One mandal with a minor-irrigation tank cascade outside HMDA (e.g. in Siddipet/Medak/Mahabubnagar) with TGRAC "Live → Partially/Totally Encroached – Agriculture" transitions | 25–40 | Agricultural ingress; Tier A only; seasonality stress test |

## 8.3 Historical imagery needed

| Purpose | Source | Period |
|---|---|---|
| Seasonal envelope & baseline | Sentinel-2 L2A (Collection-1), Sentinel-1 GRD | 2017/2019 → present |
| Long-term reference (max extent, historical losses) | Landsat 5/7/8/9; JRC Global Surface Water | 1984/1990 → present |
| Retrospective evaluation window | S2/S1 | 2023-01 → 2026-10 (train ≤ 2022, test 2023+) |
| High-res before/after for U and P strata | Cartosat-2/3 archive via Bhoonidhi (govt route) or commercial archive (Maxar/Airbus/Planet) | 2–3 epochs: ~2019, ~2022, latest |
| Visual reference for labelling | Free basemaps (respect licence: *viewing* for reference only, not derivative products) | — |

## 8.4 Reference data needed

| Data | Source | Public? | Use |
|---|---|---|---|
| Waterbody polygons + 2011/2023 status | TGRAC TIS L29/L30/L34 | Yes (measured) | Asset list; weak labels |
| FTL (final/prelim) maps | HMDA lakes portal PDFs → georeference | Yes (scans) | Governing boundary for P/U |
| FTL vectors, buffer vectors | HMDA / Irrigation / HYDRAA | **Request** | Replace digitised versions; measure our georef error |
| Govt land parcels (pilot villages) | Revenue / Bhu Bharati | **Request** | Govt-land module test |
| Known enforcement events | HYDRAA press releases, court/NGT records | Yes (text) | Recall checks (list of locations/dates) |
| Building permits / sanctioned works in pilot area | GHMC/HMDA (e.g. building permission systems) | **Request** | Distinguish authorised vs unauthorised (stage 2) |

## 8.5 Ground-truth collection

**Stage 1 (desk ground truth):**
- Two analysts independently label change events per asset for the evaluation window using S2 time series + any high-res available; adjudicate disagreements; record inter-annotator agreement.
- Event schema: polygon, from-class, to-class, first-visible date (± month), confidence, evidence used.
- Exhaustive labelling inside governing geometry + 100 m ring for all pilot assets (needed for recall).

**Stage 2 (field ground truth, with partner):**
- Every alert in pilot gets a disposition (desk or field).
- **Recall audit:** in addition, a random sample of *non-alerted* assets (e.g. 20 per cycle) receives desk high-res review or field visit to find missed events — without this, only precision is measurable.
- Field protocol: geotagged photos at 4 cardinal directions + close-ups; checklist (fill present? construction? fencing? cultivation? signage/permits?); notes; no interaction with occupants beyond department norms.

## 8.6 Performance measurement

| Metric | Computation | Stage |
|---|---|---|
| Event recall | detected events / labelled events (IoU ≥ 0.25 or centroid within 20 m), by stratum & size class | 1 |
| Event precision | true alerts / alerts | 1, 2 |
| False alerts per 100 assets per month | | 1, 2 |
| Detection latency | alert month − first-visible month | 1 |
| Minimum detectable size (empirical) | recall vs area curve; size at which recall ≥ chosen level | 1 |
| Boundary sensitivity | % of alerts whose zone class flips when switching MAPPED ↔ FTL governing geometry | 1 |
| Observation coverage | asset-months with ≥ 1 usable obs / total | 1 |
| Tier B lift | precision/recall of structure changes with vs without high-res | 1/2 |
| Triage time | median minutes per alert (logged) | 2 |
| Actionability | share of alerts referred/acted on | 2 |
| Cost | compute + imagery + analyst hours per asset-month and per true alert | 1, 2 |

### False-positive evaluation
Every false alert gets a reason code (D4 §4.10). Report the **Pareto of FP causes** per stratum (expected leading causes [HYPOTHESIS]: aquatic vegetation dynamics, seasonal drawdown misread as fill, crop cycles in tank bed, misregistration at shorelines, cloud-shadow residue, boundary error). Each cause maps to a mitigation backlog item.

## 8.7 Success criteria (to be finalised with partner)

Targets are set **after** Exp-3 baseline numbers exist; the structure is fixed now:

| Criterion | Pass condition (structure) |
|---|---|
| S1 Detection usefulness (Tier A) | Event recall for changes ≥ agreed size (e.g. ≥ 0.1 ha) in P and R strata ≥ target *R*, at false-alert rate ≤ agreed budget *B* per 100 assets/month |
| S2 Urban structures | With Tier B, recall of new structures inside FTL/buffer in U stratum ≥ target *R_B*; documented that Tier A alone fails/succeeds |
| S3 Coverage | ≥ X % of asset-months observed (S2+S1) — with explicit reporting of unobserved months |
| S4 Evidence quality | ≥ 80 % of alerts triaged by a non-GIS user without needing extra imagery (stage 2) |
| S5 Actionability | ≥ 1 alert leads to documented field action during pilot (stage 2) — a weak but essential *existence proof* |
| S6 Operability | 3 consecutive monthly cycles produced on schedule without manual fixes |
| S7 Cost | Cost per asset-month measured and extrapolated to statewide with stated uncertainty |

**Failure is a valid outcome:** if S1 fails in R stratum (e.g. agricultural cycles indistinguishable from encroachment at 10 m), the recommendation becomes "Tier A for urban/peri-urban fill only + periodic high-res sweeps" and the statewide plan changes accordingly.

## 8.8 Pilot governance & ethics
- Alerts in pilot are **internal and unverified**; never published; disclaimers on every artefact.
- Named nodal officer at partner department; fortnightly review.
- Data-sharing MoU covering use limits, retention, deletion on exit.
- No collection of personal data of occupants by the product.

## 8.9 Minimum viable pilot (if resources are very limited)
**30 waterbodies** (10 U, 10 P, 10 R), Tier A only + one high-res archive pair for U stratum, retrospective 2023–2026, two analysts for labels, one district officer for usability feedback. Duration ≈ 8–10 weeks. Produces: recall/precision/latency by stratum, FP Pareto, coverage statistics, a working dashboard demo on real alerts.
