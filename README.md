# Protecting Lakes and Government Land — Discovery, PRD & Technical Solutioning

A discovery pack for the Telangana Government innovation challenge *"Protecting Lakes and Government Land"* (TISC). Official requirement: *a satellite-based monitoring solution to monitor lakes and government lands, identify new encroachments, and generate monthly alerts.*

Prepared 2026-11-06. All data claims are cited or measured. The scripts in [`research/`](research/) reproduce the measurements.

## Documents

| # | Deliverable | File |
|---|---|---|
| 1 | Problem understanding | [docs/01-problem-understanding.md](docs/01-problem-understanding.md) |
| 2 | Data-source assessment (with measured statistics) | [docs/02-data-source-assessment.md](docs/02-data-source-assessment.md) |
| 3 | Product requirements document | [docs/03-prd.md](docs/03-prd.md) |
| 4 | Technical solution architecture | [docs/04-solution-architecture.md](docs/04-solution-architecture.md) |
| 5 | Model selection & experimentation | [docs/05-model-selection-and-experiments.md](docs/05-model-selection-and-experiments.md) |
| 6 | Database & data model | [docs/06-data-model.md](docs/06-data-model.md) |
| 7 | Implementation roadmap | [docs/07-roadmap.md](docs/07-roadmap.md) |
| 8 | Pilot design | [docs/08-pilot-design.md](docs/08-pilot-design.md) |
| 9 | Business & product viability | [docs/09-business-viability.md](docs/09-business-viability.md) |
| 10 | Final recommendation | [docs/10-final-recommendation.md](docs/10-final-recommendation.md) |
| — | References | [docs/references.md](docs/references.md) |
| — | Measured outputs | [research/outputs/](research/outputs/) (`layers_summary.md`, `quality_summary.md`, `s2_availability_summary.md`, `jaldharohar_summary.md`, `hmda_lakes.csv`) |

## Tag legend
**[OFFICIAL]** in the challenge text · **[PROPOSED]** our requirement or design · **[FACT]** cited or measured · **[ASSUMPTION]** needs validation · **[HYPOTHESIS]** to be tested · **[UNKNOWN]** could not be established · **[ESTIMATE]** order of magnitude, to be measured.

## Key findings
1. **TGRAC's public ArcGIS service holds ~38k waterbody polygons statewide with 2011 and 2023 encroachment statuses.** In 2023: 64% Live, 31% agricultural encroachment, 4% built-up. This is the strongest data asset, but no licence or methodology is published. Agricultural statuses are often reversed between epochs (3,850 encroached → Live), so they are not reliable ground truth.
2a. **Official waterbody boundaries disagree across government layers.** Median IoU between TGRAC layers, BaseLayers and the Survey of India layer is 0.36–0.58. "Inside the lake" depends on which boundary is used, so the system must carry typed boundaries with provenance.
2. **Legal FTL and buffer boundaries are public only as scanned, non-georeferenced images**, and only for the ~3,000 HMDA-area lakes (1,352 with final notification). No public government-land parcel data exists in bulk.
3. **Free optical imagery is essentially blind in Jul–Sep.** That means 0–0.7 usable Sentinel-2 observations per month, and 8–11 of 36 months in 2023–2025 had none (measured over three test areas). Monthly alerts therefore need Sentinel-1 SAR and explicit "no observation" reporting.
4. **10 m imagery suits agricultural ingress and large fill (≥ ~0.1 ha), but not individual structures.** Urban encroachment needs ≤ 1 m imagery, ideally Cartosat via the department.
5. The product is a **case-management system with change detection inside it**: suspected change → human verification → recorded decision. Satellite evidence alone does not establish legal encroachment.

## Running the research scripts
See [research/README.md](research/README.md).
