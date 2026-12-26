<div align="center">

# ARVO · Lake & Land Watch

**Open-source satellite surveillance for urban lakes and government land.**
It turns free Sentinel-1/2 imagery into reviewable, auditable alerts of suspected change, from pixels to a PDF dossier anyone can verify by its SHA-256.

[![CI](https://github.com/Dharan1729/ARVO/actions/workflows/ci.yml/badge.svg)](https://github.com/Dharan1729/ARVO/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue)
![PostGIS](https://img.shields.io/badge/PostGIS-17-336791)
![React 19](https://img.shields.io/badge/React-19-61dafb)
![Status: pilot prototype](https://img.shields.io/badge/status-pilot%20prototype-orange)

<img src="docs/img/workspace.png" width="900" alt="Officer workspace with synthetic data: alert queue on the left, lake boundary and changed area on the map, before/after imagery on the right">

<sub>Officer workspace, running on the bundled synthetic data.</sub>

</div>

---

## Why this exists

Hyderabad's lakes are filled in, built over and farmed into, one plot at a time. In practice this is usually discovered by a survey *after* the lake has lost its capacity. The data to catch it earlier is public, but nobody stitches it together:

- **About 38,000 waterbody polygons** in Telangana's public ArcGIS services carry 2011 and 2023 encroachment statuses. In 2023, **31%** were marked with agricultural encroachment and **4%** with built-up encroachment.
- **Official boundaries disagree.** The median IoU between government layers for the *same* lake is 0.36–0.58, so "inside the lake" depends on which map you trust.
- **Free optical imagery is close to blind in the monsoon.** We measured 0–0.7 usable Sentinel-2 views per month in Jul–Sep, so a monthly alert system needs Sentinel-1 radar and must report *"no observation"* honestly.

ARVO is built around one idea: **this is a case-management system with change detection inside it.** Three claims are easy to confuse, and the system keeps them apart:

| Level | The claim | Who can make it |
|---|---|---|
| **L1** | The ground changed | Satellites, with stated confidence |
| **L2** | The change may be unauthorised | A person, comparing it with a boundary of known provenance |
| **L3** | This is encroachment | The competent authority, after field verification |

A satellite signal enters at L1 as a *suspected change*. It moves up only when a human triages it, inspects it in the field and records the outcome, all on an append-only, hash-chained audit trail.

> Every alert is a suspected change, **not a legal determination**. That disclaimer is carried in every API payload, screen and PDF.

## What it does

```mermaid
flowchart LR
  A[Public registries<br/>TGRAC · SoI · Jal Dharohar · HMDA] --> R[Registry<br/>reconcile + typed boundaries]
  S[Sentinel-2 L2A<br/>Sentinel-1 RTC] --> I[Imagery<br/>STAC ingest · masking · harmonisation · co-registration]
  I --> M[Land-state model<br/>UNet++ EfficientNet-B2 · ONNX]
  R --> C
  M --> C[Change engine<br/>baselines · persistence · monsoon confirmation · scoring]
  C --> AL[Alerts + evidence chips]
  AL --> W[Dashboard & API<br/>queue · map · swipe · lifecycle · audit · PDFs]
  W --> H((Officer / field / reviewer))
  H -->|labels| C
```

| Component | Path | What it does |
|---|---|---|
| **Registry** | [`llw/registry`](llw/registry) | Merges 7 public source layers into one asset register, with match scores, typed boundaries (`MAPPED`, `BUFFER_DERIVED`, …) and provenance for every geometry. Statewide run: 51k assets in 2 min 10 s. |
| **Imagery** | [`llw/imagery`](llw/imagery) | STAC ingest of S2 L2A and S1 RTC onto a fixed 10 m grid. Includes SCL masking, processing-baseline harmonisation and co-registration QA. Pilot: 2,281 S2 + 1,196 S1 cell-dates, 0 failed tasks. |
| **ML** | [`llw/ml`](llw/ml) | Per-date land-state segmentation into water, wet vegetation, vegetation, bare soil and built-up. Any `segmentation-models-pytorch` / HF SegFormer architecture can be swapped in through YAML. ONNX export has parity checks. Also includes a bitemporal change-detection zoo (FC-Siam, TinyCD, BIT). |
| **Change engine** | [`llw/change`](llw/change) | Per-asset seasonal baselines, change tracks with a persistence state machine, a monsoon-confirmation rule for built-up/fill, zone classification (inside / buffer / adjacent), scoring and a per-cell alert budget. |
| **API** | [`llw/api`](llw/api) | FastAPI + PostGIS. Covers 7 roles, jurisdiction scoping, a 14-state alert lifecycle, field inspections with photos, a hash-chained audit log, PDF dossiers with SHA-256 verification, and OGC API Features. |
| **Dashboard** | [`frontend`](frontend) | React 19 + MapLibre. Alert queue, map, before/after swipe (true colour / land-state / SWIR), time series, overview KPIs and the monthly report. |
| **Deploy** | [`deploy`](deploy), [`docker-compose.yml`](docker-compose.yml) | Single-VM stack (PostGIS, Martin vector tiles, API, nginx) that targets a 2 vCPU / 4 GB VM. |

## Screenshots

All screenshots use the synthetic demo data that ships with the repository.

![Overview page: open alerts, ageing, status and district scorecard, on synthetic data](docs/img/overview.png)

<details>
<summary>Pilot area: 5 cells, 571 lakes around Hyderabad</summary>

![Pilot map](docs/img/pilot-map.png)
</details>

## Results so far

Everything below was measured on the pilot: **5 cells, 525 km², 571 lakes** (urban, peri-urban and rural), with imagery from 2019 to 2026.

Full methods, tables and reproduction commands are in **[docs/eval/RESULTS.md](docs/eval/RESULTS.md)**. Every number there carries a label: *weak-label agreement*, *operational proxy* or *ground truth*. There is no ground truth yet.

### Land-state segmentation (Sentinel-2, 10 m)

The split is spatially blocked. The default model trains on 3 cells, validates on a rural cell and is **tested on the held-out urban cell**, whose dense built-up edges matter most for encroachment.

| Method | Test mIoU (urban, held out) | Val mIoU (rural) | Test OA |
|---|---|---|---|
| **UNet++ EfficientNet-B2** (default) | **0.669** | **0.718** | 0.863 |
| SegFormer-B0 | 0.643 | 0.672 | 0.857 |
| Spectral-index baseline, tuned thresholds | 0.424 | 0.526 | 0.682 |
| Spectral-index baseline, literature thresholds | 0.345 | 0.347 | 0.580 |

| Robustness check | Result |
|---|---|
| Leave-one-cell-out CV (5 folds) | mIoU **0.670 ± 0.022**, vs 0.500 ± 0.045 for the tuned index baseline. The model wins every fold by 0.12–0.25. |
| Temporal hold-out (trained on 2021) | Held-out urban cell: 0.660 (2019) · 0.669 (2021) · 0.664 (2023) · 0.612 (2025). Built-up stays stable; water and bare soil drift. |
| Calibration (test cell) | ECE 0.039, mildly over-confident. Temperature scaling does not fix it, which points to domain shift. |
| ONNX Runtime, CPU | 1.4 s per cell-date, 100% class agreement with PyTorch |

Weights for the default model: [**models-v1 release**](https://github.com/Dharan1729/ARVO/releases/tag/models-v1). The SegFormer comparison weights are not distributed, because the pretrained encoder they start from is licensed for non-commercial use; the training config is in [`config/ml`](config/ml).

> ⚠️ **These are agreement scores against weak labels** (cleaned ESA WorldCover 2021), not hand-labelled ground truth. The fill class has no label source yet and is not trained.

### Change detection

There is **no measured precision yet**, because no human-verified change labels exist. These are the operational numbers for the current engine (v2, 1,344 alerts over 46 months):

| Proxy | Value |
|---|---|
| Alert volume | 5.1 per 100 lakes per month (urban 5.7 · peri-urban 5.6 · rural 4.3) |
| Alerts whose change later reverted | 53% (index-only engine: 71%). Reverted alerts are flagged and down-ranked in the queue. |
| First detection → alert | Median 239 days. Built-up/fill changes must survive a monsoon, because dry-season soil looks like construction. |
| ML vs index engine | 81% of ML alerts overlap an index alert; change type agrees 66% of the time |

**Help wanted:** a [labelling kit](docs/eval/LABELLING.md) with 250 stratified alerts is ready. Each alert has before/after evidence and a link to high-resolution historical imagery, and a scorer computes precision@k with confidence intervals. Labelling it is the single most useful contribution right now. Free 10 m imagery cannot resolve individual buildings; that is a stated limit of this tier.

### Engineering

| | |
|---|---|
| Python tests | **183 passing**, 10 skipped without downloaded imagery (`pytest`), plus CI on every push |
| End-to-end tests | **93/93 passing** (Playwright, 12 specs: auth, jurisdiction, queue, map, evidence, lifecycle, audit, reports, OGC, responsive, quality). The original QA report and the re-run are in [`e2e/REPORT.md`](e2e/REPORT.md). |
| Security | Full-codebase security and correctness review. All high and medium findings are fixed: tiles serve only the boundary view through a read-only role, ports bind to loopback, the production config fails closed, the audit hash chain is serialised and covers every column, and sessions are revocable. |
| Codebase | ~15.5k lines of Python, ~1.7k lines of TypeScript |

## Quick start (synthetic demo, no satellite downloads)

You need Docker, Python 3.11 and Node 20+.

```bash
git clone https://github.com/Dharan1729/ARVO.git && cd ARVO

# 1. Database (PostGIS, migrations applied on first boot)
docker compose up -d db

# 2. Python env
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"

# 3. Synthetic demo data: a separate DB "llw_demo" with 6 lakes, 6 alerts and generated imagery
.venv/bin/python -m llw.api.dev_fixtures

# 4. API (OpenAPI docs at http://localhost:8000/docs)
LLW_DB_URL=postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw_demo \
  .venv/bin/uvicorn llw.api.main:app --port 8000

# 5. Dashboard at http://localhost:5173
cd frontend && npm install && npm run dev
```

Log in as `officer`, `reviewer`, `auditor`, etc. with the dev-only password `LLW-demo-2026` (see [`llw/api/README.md`](llw/api/README.md#demo-users-development-only--password-llw-demo-2026)). Never use these accounts in production. The API refuses to start in production without `LLW_JWT_SECRET`.

## Running the real pipeline

The real pipeline downloads public data (~50 GB of imagery for the 5 pilot cells) and runs on a laptop. It was developed on an Apple M4 with PyTorch MPS; CUDA is not required.

```bash
.venv/bin/python -m llw.registry.cli all --scope pilot                         # asset registry
.venv/bin/python -m llw.imagery.cli ingest --cells all --sensor s2 --start 2019-01-01 --end 2026-10-31
.venv/bin/python -m llw.imagery.cli ingest --cells all --sensor s1 --start 2019-01-01 --end 2026-10-31
.venv/bin/python -m llw.ml.labels                                              # weak labels
.venv/bin/python -m llw.ml.train --config unetpp_effb2_s2                      # ~70 min on M4
.venv/bin/python -m llw.ml.infer --model data/models/unetpp_effb2_s2/v1 --cells all
.venv/bin/python -m llw.change.cli replay --mode ml --from 2023-01 --to 2026-10
.venv/bin/python -m llw.change.cli evidence --mode ml
.venv/bin/python -m llw.change.evaluate report                                 # -> data/eval/change_report.md
```

Each component's README documents its design, measured results and known issues.

## Repository layout

```
llw/            Python package: registry · imagery · ml · change · api
frontend/       React + MapLibre dashboard
db/migrations/  PostGIS schema (append-only audit, lifecycle, provenance)
config/         Pilot AOIs, class taxonomy, change-engine and model configs
deploy/         Dockerfiles, nginx, Caddy, backup script
e2e/            Playwright suite + QA report and screenshots
research/       Reproducible source probes behind the data assessment
docs/           Discovery pack: problem, data, PRD, architecture, models, pilot, business
tests/          pytest suite
```

## Design documents

| # | Document |
|---|---|
| 1 | [Problem understanding](docs/01-problem-understanding.md) |
| 2 | [Data-source assessment (with measured statistics)](docs/02-data-source-assessment.md) |
| 3 | [Product requirements](docs/03-prd.md) |
| 4 | [Solution architecture](docs/04-solution-architecture.md) |
| 5 | [Model selection & experiments](docs/05-model-selection-and-experiments.md) |
| 6 | [Data model](docs/06-data-model.md) |
| 7 | [Roadmap](docs/07-roadmap.md) |
| 8 | [Pilot design](docs/08-pilot-design.md) |
| 9 | [Business viability](docs/09-business-viability.md) |
| 10 | [Final recommendation](docs/10-final-recommendation.md) |
| — | [Engineering contracts](docs/dev/CONTRACTS.md) · [References](docs/references.md) |

## Roadmap

- [ ] **Ground truth:** a hand-labelled change evaluation set (~200–300 alerts checked against high-resolution history) so we can report precision@k and false alerts per 100 lakes per month
- [x] Fix the QA blockers in [`e2e/REPORT.md`](e2e/REPORT.md): the audit-chain race, inside-area overstatement, unmarked reverted alerts and queue paging
- [x] Leave-one-cell-out, temporal hold-out and calibration evaluation ([results](docs/eval/RESULTS.md))
- [ ] Per-sensor evidence in the change engine, so radar can veto an optical water-loss signal
- [ ] Train the fill class (needs a label source)
- [ ] Jurisdiction-filtered vector tiles for alert layers (tiles currently serve registry boundaries only)
- [ ] Separate least-privilege DB role for the API
- [ ] Foundation-model backbones (Prithvi-EO-2.0, Clay, DOFA) through [`llw/ml/models/foundation.py`](llw/ml/models/foundation.py)
- [ ] High-resolution / drone tier for building-level change and drains
- [ ] Field PWA with offline tiles; SMS/email notifications

## Data sources & attribution

- Contains modified **Copernicus Sentinel** data (2019–2026), accessed through Microsoft Planetary Computer and AWS Earth Search.
- **ESA WorldCover 2021** (CC BY 4.0) was used for weak training labels.
- Basemap © **OpenStreetMap** contributors.
- Waterbody registries come from public Telangana Remote Sensing Applications Centre (TGRAC) ArcGIS services, Survey of India, Jal Dharohar and the HMDA lakes portal. **No licence is published for these, so this repository does not redistribute the raw layers.** [`research/`](research) contains the scripts to fetch them yourself.

## Contributing

Issues and PRs are welcome, especially **labelled change examples** ([issue form](https://github.com/Dharan1729/ARVO/issues/new?template=labelled_example.yml)), new model backbones and UI work for non-GIS users. Start with [CONTRIBUTING.md](CONTRIBUTING.md), and read [`docs/dev/CONTRACTS.md`](docs/dev/CONTRACTS.md) before changing a component interface. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). To cite ARVO, use [CITATION.cff](CITATION.cff) (GitHub's "Cite this repository").

A read-only public demo that uses only synthetic data can be self-hosted from [`deploy/demo/`](deploy/demo/README.md).

## License

[Apache License 2.0](LICENSE); data and model attributions are in [NOTICE](NOTICE). Third-party data keeps its own terms (see above). Model weights were trained on Copernicus Sentinel-2 data with labels derived from ESA WorldCover 2021 (CC BY 4.0); keep that attribution when you redistribute them.
