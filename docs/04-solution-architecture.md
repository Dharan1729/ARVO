# Deliverable 4 — Technical Solution Architecture

All components are **[PROPOSED]**. Technology choices are recommendations with alternatives; final choice depends on the hosting constraints of the sponsoring department (D1 U7).

---

## 4.1 Architectural drivers (derived from D1–D3 and measured data)

| Driver | Consequence |
|---|---|
| Monthly cadence, batch nature [OFFICIAL] | Batch pipelines + orchestration; no streaming infrastructure needed. |
| ~38k mapped tanks (TGRAC), ~64k census waterbodies, state ≈ 112,000 km² | Process **per asset AOI** (clip around asset + margin), not full scenes, for analytics; full-tile processing only for statewide mosaics. |
| Free imagery is 10 m (S2) / ~20 m effective (S1) | Two-tier sensing: cheap statewide screening + targeted high-res verification. |
| Boundaries have different legal meanings | Registry stores *typed* geometries with provenance; alerting references a *governing* geometry. |
| Government users, evidentiary use | Immutable evidence store, audit chain, reproducibility. |
| Data sovereignty, possible SDC hosting | Open-source, container-based, cloud-agnostic stack; no dependency on a foreign SaaS for core function. |
| Small team (initially 1–3 engineers) | Prefer boring, well-documented components; PostGIS-centric; minimal microservices. |

## 4.2 System context

```mermaid
flowchart LR
  subgraph External_Data[External data sources]
    S2[Sentinel-2 L2A<br/>Copernicus / AWS Earth Search]
    S1[Sentinel-1 GRD]
    HR[High-res imagery<br/>Cartosat-3 via Bhoonidhi / commercial]
    TGRAC[TGRAC ArcGIS REST<br/>Tank Information System]
    HMDA[HMDA Lakes portal<br/>FTL PDFs]
    GOVT[Dept-provided data<br/>FTL shapefiles, govt parcels]
  end
  subgraph Platform[Lake & Land Watch platform]
    ING[Ingestion]
    REG[Asset registry]
    CD[Change engine]
    ALR[Alerts & case mgmt]
    UI[Web dashboard + field app]
  end
  Users[Officials:<br/>Monitoring officer, GIS analyst,<br/>Field inspector, Reviewer, Senior]
  S2 & S1 & HR --> ING
  TGRAC & HMDA & GOVT --> REG
  ING --> CD
  REG --> CD
  CD --> ALR --> UI
  UI <--> Users
  ALR -->|email/SMS| Users
  UI -->|OGC API / WMS| OtherSys[TGRAC / HMDA / HYDRAA systems]
```

## 4.3 Component architecture

```mermaid
flowchart TB
  subgraph Ingest[1 Ingestion layer]
    disc[STAC discovery worker<br/>pystac-client]
    clip[AOI clipper / ARD builder<br/>rasterio + GDAL, COG out]
    vin[Vector ingestor<br/>ArcGIS REST pager, file import]
    georef[FTL digitisation tool<br/>QGIS georeferencer workflow]
  end
  subgraph Store[2 Storage]
    obj[(Object storage S3-compatible<br/>MinIO / cloud<br/>COGs, chips, evidence — WORM bucket)]
    stac[(STAC catalogue<br/>pgSTAC)]
    pg[(PostgreSQL + PostGIS<br/>registry, observations, alerts, audit)]
  end
  subgraph Proc[3 Processing]
    qa[Quality masking<br/>SCL / s2cloudless / S1 border noise]
    idx[Index & water extent<br/>MNDWI, NDWI, NDVI, BSI, S1 VV/VH]
    base[Baseline builder<br/>per-asset seasonal envelope]
    ml[Model inference<br/>segmentation / change models<br/>PyTorch, ONNX Runtime]
    rules[Geospatial rules<br/>inside/buffer/adjacent, persistence,<br/>seasonal filter, dedup]
    score[Scoring & ranking]
  end
  subgraph Serve[4 Serving]
    api[Backend API<br/>FastAPI]
    tiles[Raster tiles TiTiler<br/>Vector tiles Martin / pg_tileserv]
    ogc[OGC API Features / WMS<br/>pygeoapi or GeoServer]
    rep[Report generator<br/>HTML→PDF]
    notif[Notifier<br/>email / SMS gateway]
  end
  subgraph Client[5 Clients]
    web[Web app<br/>React + MapLibre GL]
    mob[Field PWA<br/>offline tiles, camera, GPS]
  end
  orch[[Orchestrator<br/>Prefect or Airflow]]
  idp[[Identity provider<br/>Keycloak ↔ state SSO]]
  obs[[Observability<br/>Prometheus, Grafana, Loki]]

  disc --> stac
  disc --> clip --> obj
  vin --> pg
  georef --> pg
  clip --> qa --> idx --> base --> pg
  idx --> ml --> rules --> score --> pg
  pg --> api
  obj --> tiles
  pg --> tiles
  api --> web & mob
  tiles --> web & mob
  pg --> ogc
  api --> rep --> obj
  api --> notif
  orch -.schedules.-> Ingest & Proc
  idp -.auth.-> api
  obs -.monitors.-> Ingest & Proc & Serve
```

## 4.4 Data flow — monthly cycle

```mermaid
sequenceDiagram
  autonumber
  participant O as Orchestrator
  participant D as STAC discovery
  participant C as Clipper/QA
  participant B as Baseline/Index
  participant M as Models
  participant R as Rules+Scoring
  participant DB as PostGIS
  participant H as Hi-res tier
  participant U as Users
  loop daily
    O->>D: search new S2/S1 items intersecting monitored AOIs
    D->>DB: register acquisitions (STAC ids, footprint, cloud)
    O->>C: for each (asset, acquisition) → clip, mask, COG
    C->>DB: observation row (valid fraction, water extent, indices)
  end
  O->>B: month close: update per-asset baselines
  O->>M: run change models on assets with candidate signals
  M->>R: change rasters → polygons
  R->>DB: candidate changes (spatial class, persistence, seasonal test)
  R->>DB: alerts (new / updated / provisional), evidence chips
  R->>H: top-priority alerts → request archive/tasking
  H-->>DB: hi-res acquisitions + bitemporal result
  DB->>U: monthly report + notifications
  U->>DB: triage, field verification, decisions (audited)
  DB->>M: verified labels → training set
```

## 4.5 Satellite ingestion strategy

### Sensor roles (no single sensor does everything)

| Tier | Sensor | Role | Cadence achievable | Cost |
|---|---|---|---|---|
| A1 | **Sentinel-2 L2A** (10 m VNIR, 20 m SWIR) | Primary screening: water extent, vegetation loss, bare-soil/fill, impervious/built-up growth at ≥ ~0.1–0.5 ha scale | Nominal 5-day; usable clear obs vary strongly by season — measured in `research/outputs/s2_availability_summary.md` (see D2 §2.6) | Free |
| A2 | **Sentinel-1 GRD** (C-band, IW ~20 m) | Monsoon-season water extent; corroborate fill (water→land) when optical is cloudy; built-up via bright double-bounce (coarse) | ~12-day (S1A + S1C; S1B lost Dec 2021) | Free |
| A3 | **Landsat 8/9** (30 m) | Long history (1980s→) for baseline/dossiers; gap-fill | 8-day combined | Free |
| A4 | **NISAR L-band** (from 2025/26) | Evaluate later for wet-season change; L-band penetrates vegetation | 12-day | Free (L-band via ASF) |
| B1 | **Cartosat-3** (0.28 m PAN / 1.1 m MX, per NRSC docs) or Cartosat-2 series archive | Verification of high-priority alerts; small-structure detection; historical dossiers | On request / archive | Govt-user free *if confirmed*; priced via NSIL for others |
| B2 | **Commercial VHR** (Maxar/Vantor, Airbus Pléiades Neo, Planet SkySat) | Fallback for tasking urgency / archive gaps | Tasking days–weeks | Quoted per km², minimum orders (D9) |
| B3 | **Planet PlanetScope** (~3 m daily) | Optional mid-tier for HMDA region if licensed | Daily | Subscription |
| C | **Drone / LiDAR / ground survey** (state-run) | Legal demarcation; outside product, consumed as data | Ad hoc | Govt |

### Ingestion mechanics
- **Discovery:** STAC API search per monitored AOI bounding boxes, batched by MGRS tile. Primary: Copernicus Data Space (official ESA) ; secondary mirror: Element 84 Earth Search on AWS (public COGs, used by our probe). Choose the one reachable from the hosting environment; both expose STAC.
- **Clipping, not mirroring:** download only windowed reads (COG range requests) for asset AOIs (asset envelope + 250 m margin), reprojected to a fixed per-asset grid (UTM 44N or 43N by longitude; 10 m pixel snapped) → guarantees pixel alignment across time (no resampling drift).
- **Quality:** use S2 SCL + optional `s2cloudless`/Cloud Score+-style probability; record `valid_fraction` per asset-observation; drop observations with valid fraction < threshold *for that asset* (not per scene: scene-level cloud % disagreed with AOI-level usability on ~10 % of AOI-dates in our measurement, see D2 §2.6).
- **Processing baseline harmonisation:** S2 processing baseline 04.00 (Jan 2022) introduced a +1000 DN radiometric offset in L2A; use Collection-1 reprocessed archive (consistent baseline) or apply offset correction; record baseline per observation.
- **S1:** GRD → thermal noise removal, calibration to σ⁰, terrain correction (Copernicus DEM 30 m), speckle filter (Lee/refined Lee) via ESA SNAP / `sarsen` / pyroSAR — or consume ready-made **S1 RTC** (e.g. from Planetary Computer) if acceptable for hosting.
- **High-res tier:** manual or semi-automatic order; imagery ingested as COG + STAC item with licence metadata (licence constrains who may view — enforce in tiler).

## 4.6 Asset registry design (summary — full schema in D6)

Principles:
1. **Source records are immutable** — every imported feature (e.g. TGRAC L29 FID 3 retrieved 2026-11-06) is kept as-is with a content hash.
2. **Canonical asset** = the real-world waterbody/parcel; links to N source records via a **match table** (method, score, approved_by).
3. **Typed boundaries** — each boundary row has `boundary_type` ∈ {MAPPED, FTL_PRELIM, FTL_FINAL, BUFFER_NOTIFIED, BUFFER_DERIVED, CADASTRAL_SHIKAM, GOVT_PARCEL, OBSERVED_MAX_WATER, OBSERVED_WATER(date)}, `legal_status`, `source_record_id`, `valid_from/valid_to`, `positional_accuracy_m`.
4. **Governing geometry** per asset is an explicit pointer with reason; changes are audited.
5. **Observed water** is never written into legal boundary types.

Reconciliation algorithm (proposed):
- Candidate pairs via spatial index (intersects or within 50 m).
- Score = w₁·IoU + w₂·containment + w₃·name similarity (transliteration-normalised Telugu/English, e.g. *cheruvu/kunta/tank* tokens stripped) + w₄·same village code.
- Auto-accept above high threshold, auto-reject below low threshold, human review between. (Thresholds set from the measured IoU distributions in `research/outputs/quality_summary.md`.)
- One-to-many/many-to-one allowed (one tank split into two polygons in one source).

## 4.7 Geospatial database design (summary)
- **PostgreSQL 16 + PostGIS 3.4**; geometries stored in EPSG:4326 for interchange **and** computed in a metric CRS (UTM 44N/43N) via generated columns or on-the-fly `ST_Transform` for area/buffer.
- **pgSTAC** for acquisition catalogue (keeps raster metadata queryable with the same DB).
- Partitioning: `observation` and `change_candidate` partitioned by month; `audit_event` append-only partitioned by month.
- Spatial indexes (GiST) on all geometry columns; BRIN on time columns of large tables.
- Row-level security for jurisdiction scoping (district/mandal codes on assets, propagated to alerts).

Alternative considered: GeoParquet + DuckDB-spatial for analytics. **Recommendation:** keep PostGIS as system of record; export GeoParquet snapshots for analytics/ML.

## 4.8 Computer-vision architecture (summary — full comparison in D5)

```mermaid
flowchart LR
  subgraph TierA[Tier A — statewide screening, 10 m, CPU-heavy]
    a1[Per-asset S2/S1 time series] --> a2[Water/land probability per date<br/>MNDWI/NDWI + S1 VV threshold<br/>→ later: light segmentation model]
    a2 --> a3[Per-asset seasonal envelope<br/>max/min/percentile water extent by month]
    a1 --> a4[Land-cover change signal<br/>impervious / bare-soil / vegetation<br/>per-pixel trajectory breaks]
    a3 & a4 --> a5[Candidate change polygons]
  end
  subgraph TierB[Tier B — targeted, ≤1–3 m, GPU]
    b1[Hi-res before/after chips] --> b2[Bitemporal change model<br/>Siamese / transformer CD]
    b1 --> b3[Building/structure segmentation]
    b2 & b3 --> b4[Structure-level change polygons]
  end
  a5 -->|priority > τ| TierB
  a5 --> rules[Geospatial rules + scoring]
  b4 --> rules
  rules --> alerts[Alerts]
  alerts --> human[Human review]
  human -->|labels| train[(Training set)]
  train -.retrain.-> a2 & a4 & b2 & b3
```

## 4.9 Temporal change-detection pipeline (Tier A detail)

Per asset *a*, per valid observation *t*:

1. **Clip & mask** on fixed grid; valid mask *Vₜ*.
2. **Per-pixel features**: B2,B3,B4,B8,B11,B12 reflectance; MNDWI = (G−SWIR1)/(G+SWIR1) [Xu 2006]; NDWI = (G−NIR)/(G+NIR) [McFeeters 1996]; NDVI; NDBI = (SWIR1−NIR)/(SWIR1+NIR) [Zha 2003]; BSI. S1: VV, VH σ⁰ dB.
3. **Water probability** *pₜ(water)* — initially threshold/Otsu on MNDWI within asset AOI + S1 VV < τ; later a learned per-pixel classifier (e.g. gradient boosting or light U-Net) trained on local labels and JRC GSW priors.
4. **Seasonal envelope (baseline)**: for each pixel, from ≥ 3 prior years: frequency of water by calendar month; *max-extent mask* (ever-water in recent N years); land-cover modal class. This answers "is this dry pixel *expected* to be dry this month?".
5. **Change signals**:
   - *Hydrological*: pixel in max-extent mask (historically wet in this month) now **dry and showing non-vegetated, non-soil-moisture spectral signature** across ≥ k observations → possible fill/occupation.
   - *Surface-material*: transition to impervious/built (NDBI↑, NDVI↓, SWIR/NIR pattern; S1 VV↑ persistent) or bare/fill (BSI↑) inside governing geometry or buffer.
   - *Trajectory break*: per-pixel time-series break detection (e.g. BFAST-lite/CCDC-style harmonic model residuals) — robust to seasonality because the model *includes* the seasonal cycle.
6. **Polygonise** contiguous changed pixels (min mapping unit configurable, e.g. ≥ 5 pixels = 500 m²); compute area, centroid, overlap with each boundary type.
7. **Persistence**: candidate state machine NEW(1 obs) → PERSISTENT(≥ k obs over ≥ d days) → ALERT; candidates that revert (pixel returns to water/veg) are closed as TRANSIENT.
8. **Seasonal filter**: water loss alone, within historical seasonal range, with no surface-material change ⇒ *no alert* (logged as "seasonal drawdown").
9. **Scoring**: confidence (model prob × persistence × observation quality) and severity (location class × change class × area × asset priority).
10. **Evidence**: generate chips from best before/after observations (closest-in-season pair, highest valid fraction), sparkline, metrics.

Temporary vs permanent change: permanence is *inferred* from persistence across observations and across seasonal phases — e.g. a change that remains through the following monsoon refill is very unlikely to be seasonal. Hence the system distinguishes **provisional** (seen ≥ 1–2 times) from **confirmed-persistent** (seen across ≥ 1 wet/dry transition) alerts.

## 4.10 Alerting & human review

```mermaid
stateDiagram-v2
  [*] --> NEW
  NEW --> TRIAGED: desk review
  NEW --> MERGED: duplicate
  TRIAGED --> DISMISSED: reason code
  TRIAGED --> NEEDS_HIRES
  NEEDS_HIRES --> TRIAGED: hi-res evidence attached
  TRIAGED --> ASSIGNED_FIELD
  ASSIGNED_FIELD --> FIELD_VERIFIED
  FIELD_VERIFIED --> NO_ENCROACHMENT
  FIELD_VERIFIED --> AUTHORISED_WORK
  FIELD_VERIFIED --> SUSPECTED_ENCROACHMENT
  SUSPECTED_ENCROACHMENT --> REFERRED: to Revenue / HYDRAA / Irrigation
  REFERRED --> ACTION_RECORDED
  ACTION_RECORDED --> CLOSED
  NO_ENCROACHMENT --> CLOSED
  AUTHORISED_WORK --> CLOSED
  DISMISSED --> CLOSED
  CLOSED --> REOPENED: new change at same location
  REOPENED --> TRIAGED
```

Dismissal reason codes feed model QA: `CLOUD_SHADOW`, `MISREGISTRATION`, `SEASONAL_WATER`, `AGRI_CYCLE`, `AUTHORISED_WORK`, `BOUNDARY_ERROR`, `PRE_EXISTING`, `OTHER`.

## 4.11 API & dashboard architecture

- **Backend:** FastAPI (Python — same language as the pipeline; shared models), SQLAlchemy + GeoAlchemy2, Pydantic schemas; async where useful.
- **Endpoints (indicative):** `/assets`, `/assets/{id}/boundaries`, `/assets/{id}/timeseries`, `/alerts?district=&status=&severity=`, `/alerts/{id}/evidence`, `/alerts/{id}/transitions` (POST with reason), `/inspections`, `/reports/monthly/{district}/{yyyy-mm}`, `/audit?entity=`.
- **Raster tiles:** TiTiler (dynamic COG tiling; mosaics via pgSTAC). **Vector tiles:** Martin or pg_tileserv straight from PostGIS (fast, simple). **Interoperability:** pygeoapi (OGC API Features) or GeoServer (WMS/WFS) for government GIS clients — GeoServer if the department already standardises on it.
- **Frontend:** React + MapLibre GL JS (open-source, vector tiles, swipe compare plugin). Alternative: OpenLayers (stronger for OGC/WMS-heavy and non-Web-Mercator use). Recommendation: MapLibre for UX; OpenLayers if department needs native WMS/WMTS reprojection.
- **Field app:** PWA (offline tile packages via PMTiles, IndexedDB queue) — avoids app-store distribution issues; Android wrapper later if required.
- **Reports:** HTML templates → PDF (WeasyPrint); map snapshots rendered server-side.
- **Auth:** Keycloak (OIDC) federated to state SSO if available; RBAC + jurisdiction claims; PostgreSQL RLS as defence in depth.

## 4.12 Deployment architecture

```mermaid
flowchart TB
  subgraph DMZ
    waf[WAF / reverse proxy<br/>NGINX]
  end
  subgraph App[Kubernetes or Docker Compose cluster]
    web[web + api pods]
    tiler[TiTiler pods]
    mvt[Martin pods]
    work[pipeline workers CPU]
    gpu[GPU worker — on demand]
    orch[Prefect/Airflow]
    kc[Keycloak]
  end
  subgraph Data
    pg[(PostgreSQL/PostGIS<br/>primary + replica)]
    s3[(Object storage<br/>MinIO / cloud, object-lock)]
  end
  internet((Internet:<br/>Copernicus / AWS STAC)) --> work
  users((Officials)) --> waf --> web & tiler & mvt
  web & work & tiler & mvt --> pg
  work & tiler --> s3
  orch --> work & gpu
```

### Hosting options

| Option | Pros | Cons | Fit |
|---|---|---|---|
| **State Data Centre (Telangana SDC) / dept on-prem** | Full sovereignty; existing security processes; no recurring cloud bill | Slow provisioning; GPU scarce; egress to Copernicus may be restricted; ops burden | Long-term production if dept mandates |
| **MeghRaj-empanelled Indian cloud** (e.g. CSPs with MeitY empanelment, India regions) | Elastic; GPUs on demand; compliant with GoI cloud policy | Procurement via GeM/empanelment; recurring cost | **Recommended for pilot→production** |
| **Commercial hyperscaler India region** (AWS Mumbai/Hyderabad, Azure, GCP) | Fast start; S2 COGs already on AWS (no egress for reads in us-west-2 only — note Earth Search bucket is in us-west-2, so cross-region egress applies) | Must be empanelled for govt; sovereignty review | Prototype / pilot (if empanelled) |
| **Hybrid**: processing in cloud, system of record + evidence in SDC | Balances GPU elasticity with sovereignty | Two environments to secure; data sync | Good compromise for statewide scale |

Data sovereignty notes: Sentinel/Landsat data are open; sovereignty concern centres on *derived* government data (boundaries, alerts, decisions, field photos, any land-record PII) → keep these in India-resident storage under department control. Cartosat/commercial licences may restrict hosting/sharing — encode licence on each STAC item.

### Sizing (order of magnitude, to be validated in D5 experiments) [ESTIMATE]
- Per-asset clips: ~38k assets × (median AOI ~ 30×30 px at 10 m incl. margin… large lakes far bigger) × ~10 bands × ~70 S2 obs/yr — storage is dominated by large reservoirs; estimate **< 1–3 TB/yr** for clipped ARD at 10 m (verify with pilot).
- Compute: index + rule pipeline is CPU-vectorisable; statewide monthly run is plausibly **tens of CPU-hours** — not GPU-bound. GPU only for Tier B and optional Tier A learned models.
- These are estimates; D7 Phase 3 exit criteria include measuring them.

## 4.13 Observability & operations
- Pipeline metrics: acquisitions discovered/ingested, assets observed per month, valid-fraction distribution, alerts/month by district, model inference latency, failed tasks.
- Data-quality monitors: sudden drop in observations (sensor outage, e.g. S2B geolocation issue notice Nov 2026 on CDSE), drift in water-probability distributions.
- Alert-quality monitors: dismissal rate by reason code per month — leading indicator of model regressions.
- Runbooks for: STAC source outage (switch mirror), late data, re-processing a month with a new model version (versioned outputs; old alerts preserved).
