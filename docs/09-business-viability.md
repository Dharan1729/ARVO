# Deliverable 9 — Business & Product Viability

Two columns of evidence are kept separate throughout: **Validated** (there is documentary evidence) and **Speculative** (plausible, unproven). No revenue figures are forecast; they would be fiction at this stage.

---

## 9.1 Demand signals

| Signal | Validated? | Evidence |
|---|---|---|
| Telangana government wants satellite monitoring of lakes and govt land with monthly alerts | **Validated (problem statement)** | Challenge text [OFFICIAL] |
| State actively enforces lake protection in Hyderabad region | **Validated** | HYDRAA reclamation actions, FTL/buffer mapping drive for 1,095 lakes in ORR, public FTL portal (Sept 2026) — [Siasat](https://www.siasat.com/hydraa-launches-portal-to-check-ftl-before-buying-homes-3540671/), [NewsMeter](https://newsmeter.in/regional/telangana/hydraa-to-use-satellite-imagery-to-conserve-govt-lands-determine-lake-ftls-741168) |
| State already invests in remote sensing for waterbodies | **Validated** | TGRAC Tank Information System (38k tank polygons, 1940–2023 status fields) — measured |
| Courts pushing completion of FTL notifications | **Validated** | Telangana HC directions to HMDA (press); NGT OA 156/2016 status reports |
| Willingness to *pay* for an external monitoring product | **Speculative** | No tender or budget line found. HYDRAA works with NRSC (a government agency) — the government may prefer in-house/PSU capability |
| Demand from other Indian states | **Speculative** | Similar lake-protection institutions exist (e.g. Karnataka KTCDA — [Mongabay](https://india.mongabay.com/2025/12/environmentalists-concerned-over-size-based-buffer-zones-for-water-bodies/)); not validated as buyers |

**Competitive/alternative landscape [FACT where cited]:**
- **NRSC/ISRO** already supports HYDRAA with imagery and DEMs → the government has a sovereign, low-cost alternative for imagery *and* expertise. Our value must be the **operational product** (registry + monthly pipeline + workflow + audit), not imagery or one-off analysis.
- **TGRAC** (state agency) has GIS capability and the data → it is either the *customer's technical arm*, a *partner/operator*, or a *competitor*. Partnering is the most credible route.
- **Private geospatial firms** in India (survey/GIS services, satellite analytics start-ups) and **property-tech** players (e.g. sites overlaying FTL maps for buyers) — not analysed in depth; assume competitive tenders.

## 9.2 Procurement & deployment models (Indian government context)

| Model | How it typically works | Fit | Notes |
|---|---|---|---|
| **Challenge → pilot (PoC) grant/work order** | Innovation challenges can lead to a paid or unpaid PoC with a department | Most likely immediate path | Platform benefits are "opportunities", not commitments [OFFICIAL] |
| **Nomination / limited tender to PSU/state agency** | Govt often routes work via PSUs or state agencies (e.g. TGRAC, state IT agency) | Medium — we would be sub-contractor/technology partner | Partnering with TGRAC or an empanelled SI |
| **Open tender (QCBS / L1) via state e-procurement or GeM** | Production-scale contract | Medium-term | Requires turnover/experience criteria a start-up may not meet → consortium with SI |
| **SaaS subscription on GeM** | Listing as a service on Government e-Marketplace | Possible for later years | Cloud hosting must be MeitY-empanelled |
| **Startup-friendly procurement** (state startup policies, relaxed EMD/experience) | Some states relax criteria for recognised startups | Check Telangana policy (T-Hub / state innovation cell) | [ASSUMPTION — verify current Telangana procurement relaxations] |

## 9.3 Pricing models (options, not recommendations of price level)

| Model | Unit | Pros | Cons |
|---|---|---|---|
| **Annual monitoring contract (fixed)** | per district or state per year | Predictable for govt budgets | Risk on alert volume/imagery costs |
| **Per-asset per-year** | monitored waterbody / parcel | Scales with coverage; easy to explain | Small tanks and large reservoirs cost differently |
| **Per-area per-year** | km² monitored | Aligns with imagery costs | Asset-centric officials think in lakes, not km² |
| **Tiered**: Tier A (free imagery) flat fee + Tier B pass-through imagery at cost + per-verification fee | mixed | Separates fixed platform cost from variable imagery cost — **most transparent** | More complex contract |
| **Implementation + O&M** (one-time build + annual O&M %) | project | Standard in govt IT | Build cost borne up-front |

**Recommendation [PROPOSED]:** price as *implementation + annual O&M* with imagery as a **separate pass-through line** (or government-supplied). Keeps the platform price independent of imagery market volatility.

## 9.4 Cost structure (drivers; magnitudes to be measured in pilot)

| Cost element | Driver | What we know | Status |
|---|---|---|---|
| Free imagery (S2/S1/Landsat/NISAR-L) | Compute + egress only | Free and open | **Validated** |
| Cartosat-3 / Indian high-res | Govt vs non-govt user | NRSC materials indicate data free for Government users and priced via NSIL for others ([Bhoonidhi newsletter 2022](https://bhoonidhi.nrsc.gov.in/bhoonidhi_resources/help/newsletters/Bhoonidhi%20Newsletter%20May-Aug%202022.pdf), [NSIL FAQ](https://www.nrsc.gov.in/sites/default/files/pdf/Announcements/Commercial_Products_Ordering_at_Bhoonidhi_thr%E2%80%99_NSIL_Interface_FAQ_v1.0.pdf), [Bhoonidhi Space Policy](https://bhoonidhi.nrsc.gov.in/bhoonidhi_resources/help/UIM2024/4-UIM2024-Bhoonidhi_SpacePolicy_Implementation.pdf)) | **Partly validated** — confirm for the department as GE |
| Commercial VHR | km², archive vs tasking, min order | Public list prices are rare. Example *reseller* data point (UK G-Cloud 14, 2024): SkySat archive 5,000 km² for £29,250 on a 12-month subscription ([G-Cloud doc](https://assets.applytosupply.digitalmarketplace.service.gov.uk/g-cloud-14/documents/93283/624361565153865-pricing-document-2024-05-06-2002.pdf)); UP42 lists SkySat catalogue at credits/km² with 25 km² minimum ([UP42](https://docs.up42.com/data/datasets/skysat)) | **Indicative only; get India quotes** |
| Compute (Tier A) | assets × observations | CPU-bound; estimated tens of CPU-hours/month statewide (D4 §4.12) | Estimate — measure in P3 |
| Compute (Tier B) | escalated alerts | GPU minutes–hours/month | Estimate |
| Storage | clipped ARD + evidence, 10-yr retention | ~TB scale/yr (estimate) | Estimate |
| People: ops/support | districts, users | 1–2 FTE support for statewide; GIS analyst for registry upkeep | Estimate |
| Field verification | alerts/month | **Borne by government** — biggest real cost of the *system*, though not in our price | Key constraint for alert budget |

Implication: for Tier A, *people and field verification* dominate cost, not compute or imagery. For Tier B, imagery dominates unless Cartosat is free to the department.

## 9.5 Support & maintenance requirements
- Monthly pipeline monitoring & incident response (late data, source outages).
- Registry maintenance as new FTL notifications are issued (HMDA issues notifications continuously — measured: final notifications dated 2016–2026).
- Model re-validation each season/year; drift monitoring; retraining from reviewed labels.
- User training (district officers rotate frequently — onboarding must be repeatable; Telugu materials).
- Security patches, annual audit, backups/DR drills.

## 9.6 Expansion — other states
| Factor | Transferable | Needs per-state work |
|---|---|---|
| Tier A pipeline, models (re-validated) | Yes | Regional re-calibration (climate, soil, crop calendars) |
| Registry schema, workflow, audit | Yes | Boundary types/legal instruments differ by state |
| Data sources | No | Each state has its own waterbody inventories (state remote-sensing centres, Bhuvan state portals) and legal regimes |
| Census baseline (Jal Dharohar) | Yes (national) | — |
| Procurement | No | Per-state |

## 9.7 Other applications of the same platform [SPECULATIVE]
Same core (asset registry + monthly change surveillance + human-review workflow):
- Forest land & eco-sensitive zone encroachment.
- Urban nala/storm-drain encroachment (linear assets; needs high-res).
- Riverbed sand-mining monitoring.
- Government land banks (industrial parks — e.g. TGIIC land) & endowment/waqf land monitoring.
- Canal and irrigation infrastructure right-of-way.
- Post-desilting verification of tanks (e.g. tank rehabilitation programmes) — water-spread recovery monitoring.
- Unauthorised layout/plotting detection for urban development authorities.

## 9.8 Viability assessment

| Dimension | Assessment |
|---|---|
| **Technical** | Feasible for Tier A on free data (rural/agricultural ingress, large fill); urban structure detection depends on high-res access. |
| **Data access** | Waterbody boundaries: public. Legal FTL: scanned PDFs (HMDA) — machine-readable only via digitisation or govt sharing. Govt land: blocked without Revenue data. |
| **Administrative** | Value depends on department capacity to act on alerts; unknown. |
| **Commercial** | Unvalidated willingness to pay; sovereign alternatives (NRSC, TGRAC) exist; best positioned as **technology partner** to TGRAC/department rather than standalone vendor. |
| **Sustainability** | Recurring O&M contract plausible if pilot shows alerts lead to action; must avoid becoming a one-off demo. |

**Bottom line:** a sustainable product is plausible **only if** (1) a department owns the alert workflow and (2) the product integrates with, rather than duplicates, TGRAC/HMDA/HYDRAA systems. Neither is validated yet; the pilot should be designed to test both (D8).
