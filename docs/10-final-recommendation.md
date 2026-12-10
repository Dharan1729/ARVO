# Deliverable 10 — Final Recommendation

## 10.1 Recommended product scope

**Build a change-surveillance and case-management system for protected waterbodies, with government land as a second module gated on Revenue data.**

| In scope (v1) | Deferred |
|---|---|
| Canonical waterbody registry from TGRAC + BaseLayers + Jal Dharohar + HMDA, with typed boundaries and provenance | Government-land module (until parcel data is shared) |
| Monthly Tier A screening (S2 + S1) inside/around governing geometry, with seasonal logic and persistence | Statewide high-res sweeps |
| Tier B high-res verification for prioritised alerts (Cartosat via the department, or commercial archive) | Super-resolution, 3D/height change |
| Alert queue, evidence page, lifecycle, audit, monthly district PDF | Citizen reporting / public portal |
| Field verification PWA (simple) | Native mobile apps, integration with e-office |
| OGC API output for TGRAC/HMDA/HYDRAA consumption | Deep integration with Bhu Bharati |

The official requirement is met by: *satellite-based* (Tier A/B) · *lakes and government lands* (waterbodies now, govt land when data allows) · *new encroachments* (persistent, non-seasonal change relative to a frozen reference state) · *monthly alerts* (monthly batch with explicit no-observation status).

## 10.2 Recommended technical approach

- **Sensing:** tiered — Sentinel-2 (dry/post-monsoon) + Sentinel-1 (monsoon) for statewide screening; ≤ 1 m imagery only for escalated or high-priority urban assets.
- **Analytics:** per-asset fixed-grid time series → water/land-state per observation (indices first, then small U-Net/SegFormer-B0 on a 6-class taxonomy W/WV/V/S/F/I) → seasonal envelope + break detection → geospatial rules (zone, min area, persistence, seasonal test) → scored alerts.
- **High-res:** bitemporal CD (BIT/TinyCD) bootstrapped with single-temporal (ChangeStar-style) training and SAM-based proposals reviewed by analysts.
- **Platform:** PostGIS + pgSTAC, COGs in object storage with retention lock, Prefect/Airflow, FastAPI, TiTiler + Martin, React + MapLibre, Keycloak; container-based, deployable to SDC or MeghRaj-empanelled cloud.
- **Human-in-the-loop by design:** every alert is a "suspected change" (L2), never a legal finding (L3).

## 10.3 Strongest available data sources
1. **TGRAC Tank Information System**: ~38k polygons statewide, queryable, with **2011 and 2023 encroachment statuses** (2023, measured: 64 % Live, 31 % agricultural encroachment, 4 % built-up). This is the strongest asset and the best partnership lead. Caveats: agricultural statuses reverse often between epochs; boundaries agree only moderately with other official layers (median IoU 0.4–0.6); no licence or methodology is published.
2. **Sentinel-2 / Sentinel-1**: free, consistent, 2015/2017 onward; S2 alone leaves Jul–Sep blind (measured).
3. **HMDA Lakes portal**: the only public *legal* boundary reference (2,980 lakes, 1,352 final notifications), available only as scanned images.
4. **Jal Dharohar census**: an independent statewide inventory of 64k points with ownership and an encroached flag.

## 10.4 Biggest unresolved risks

| Risk | Type | Why it can sink the product even if the model works | Mitigation |
|---|---|---|---|
| R1 No department owns the alerts / no field capacity | Administrative | Alerts with no action are noise | Secure a named sponsor before Phase 8; size the alert budget to field capacity |
| R2 Legal boundaries unavailable as vectors | Data / legal | "Inside FTL" claims rest on mapped polygons or our own digitisation → contestable | Request vectors; label the boundary source on every alert; georeferencing with recorded RMSE |
| R3 Government land data unavailable | Data | Half of the official problem stays unaddressed | Ship the waterbody module; formal data request to Revenue |
| R4 Free imagery can't see the urban encroachments that matter | Technical | Urban stakeholders (HYDRAA/HMDA) care about structures | Tier B imagery via the department (Cartosat) or a budget line |
| R5 False-alert flood from seasonal/agricultural dynamics | Technical | Users lose trust quickly | Seasonal envelope, persistence, alert budget, reason-code feedback |
| R6 Duplication of TGRAC/NRSC/HYDRAA efforts | Institutional | Government may build in-house | Position as an operational layer on top of TGRAC data and NRSC imagery; offer integration and handover |
| R7 Unknown licence for TGRAC data | Legal | Using it in a product without permission is risky | Seek written permission early |
| R8 TGRAC status labels have unknown accuracy | Technical | Evaluation is biased if they're treated as truth | Audit a sample against imagery; use them as strata, not truth |

## 10.5 Minimum viable pilot
D8 §8.9: **30 waterbodies (10 urban, 10 peri-urban, 10 rural)**, retrospective 2023–2026, Tier A plus one high-res archive pair for the urban set, two annotators, one district-officer usability session, about 8–10 weeks. Outputs: recall, precision and latency by stratum; false-positive Pareto; coverage statistics; a working dashboard on real data.

## 10.6 Complexity & resources (indicative)

| Stage | Team | Duration | Infra |
|---|---|---|---|
| MVP pilot (Stage 1, public data) | 2 engineers + 1 part-time GIS analyst | ~3 months | Laptop (M4) + small cloud VM/DB; a few GPU-hours |
| Operational pilot (Stage 2) | + 1 product/field-liaison person | +3–4 months | Hosted pilot environment; high-res imagery for ~20–50 urban lakes |
| Statewide | 4–6 people (eng, ML, GIS, support) | +6 months | CPU cluster for Tier A; on-demand GPU; ~TB/year storage |

Complexity is moderate for the technology and high for institutions and data. Most schedule risk sits outside engineering.

## 10.7 Build first
1. **Asset registry with provenance**, populated for the pilot from TGRAC, BaseLayers, Jal Dharohar and HMDA (plus georeferenced FTL for the HMDA pilot lakes).
2. **Per-asset S2/S1 observation pipeline** on fixed grids, with explicit observation status.
3. **Seasonal envelope + rules-based Tier A change**, evaluated retrospectively on a labelled set. This is the honest baseline every ML model must beat.
4. **Evidence page + alert queue** (minimal UI) to put real alerts in front of real officials early.

## 10.8 Deliberately postpone
- Foundation-model fine-tuning (only after the baseline exists and labels prove the bottleneck).
- Statewide rollout and the government-land module (until data and a sponsor exist).
- Native mobile apps, citizen portal, SMS integrations beyond email.
- Super-resolution and generative imagery (unsuitable for evidence).
- Complex microservices or Kubernetes (Docker Compose is enough for the pilot).

## 10.9 Immediate next actions
1. Get the full gated challenge page (judging criteria, sponsoring department, any provided data).
2. Send the data and clarification request (U1–U10 in D1) to the sponsor, TGRAC and HMDA.
3. Choose the 30 pilot waterbodies using the D8 criteria and the measured TGRAC 2011→2023 transitions.
4. Georeference 5 HMDA FTL PDFs to measure effort and achievable RMSE.
5. Run Exp-1 (index baseline) on the pilot set.
