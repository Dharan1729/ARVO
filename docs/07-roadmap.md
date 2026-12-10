# Deliverable 7 — Implementation Roadmap

Durations assume a core team of **2–3 engineers (geospatial/ML + full-stack) + 1 GIS analyst (part-time annotation)**, with phases overlapping where dependencies allow. They are planning estimates, not commitments. Government-dependent steps (data sharing, pilot approval) are the critical path and are outside the team's control.

```mermaid
gantt
  dateFormat  YYYY-MM-DD
  title Indicative timeline (weeks from start)
  section Foundations
  P1 Research & source validation      :p1, 2026-11-09, 4w
  P2 Data acquisition & asset inventory :p2, after p1, 6w
  P3 Baseline geospatial pipeline       :p3, 2026-12-07, 6w
  section Models
  P4 Initial CV experiments             :p4, after p3, 6w
  P5 Temporal change detection          :p5, after p4, 6w
  section Product
  P6 Pilot dashboard                    :p6, 2027-01-18, 8w
  P7 Human verification & alerting      :p7, after p6, 6w
  section Pilot & scale
  P8 Pilot evaluation (≥3 monthly cycles):p8, after p7, 14w
  P9 Statewide scaling                  :p9, after p8, 24w
```

---

## Phase 1 — Research & source validation (≈ 4 weeks)
| | |
|---|---|
| **Deliverables** | This discovery pack (D1–D10); probe scripts & measured data-quality reports (`research/`); list of questions for sponsoring department; draft data-sharing request letter |
| **Dependencies** | None (public data) |
| **Risks** | Gated challenge page details unknown; sponsoring department unclear |
| **Exit criteria** | (1) Every data source in D2 tagged with measured availability/quality; (2) sponsoring department & pilot scope questions sent; (3) go/no-go on Tier A feasibility from Exp-0 (usable observation counts) |
| **Status** | Largely done in this pack (Exp-0 S2 availability measured) |

## Phase 2 — Data acquisition & asset inventory (≈ 6 weeks)
| | |
|---|---|
| **Deliverables** | PostGIS registry populated for pilot districts from TGRAC L29/L34, BaseLayers L14, SOI L32, Jal Dharohar points, HMDA lake list; reconciliation with match scores; manual review UI (QGIS project acceptable at this stage); georeferenced FTL boundaries for pilot HMDA lakes (from scanned PDFs) **or** official vectors if provided |
| **Dependencies** | Phase 1; *government*: FTL vectors / govt-land parcels (optional but decisive) |
| **Risks** | Scanned FTL maps hard to georeference (lack of control points); licence constraints on TGRAC data reuse (no licence published); govt land data not available |
| **Exit criteria** | 100 % of pilot assets have ≥ 1 typed boundary with provenance; reconciliation reviewed for all matches with score in ambiguous band; georef RMSE recorded for each digitised FTL; data-gap register updated |

## Phase 3 — Baseline geospatial pipeline (≈ 6 weeks, overlaps P2)
| | |
|---|---|
| **Deliverables** | STAC discovery + AOI clipper (S2 L2A, S1 GRD) to fixed grids; quality masking; per-observation water/indices; per-asset seasonal envelope; Prefect/Airflow flows; observation table populated 2019→now for pilot |
| **Dependencies** | P2 (asset AOIs) |
| **Risks** | S2 processing-baseline inconsistencies; STAC endpoint changes; S1 preprocessing complexity |
| **Exit criteria** | Re-running a month reproduces identical outputs (hash match); co-registration median error < 0.5 px on sample; compute & storage per asset-year measured and extrapolated to statewide |

## Phase 4 — Initial computer-vision experiments (≈ 6 weeks)
| | |
|---|---|
| **Deliverables** | Labelling guide; labelled eval set (300–500 assets); Exp-1 (indices), Exp-2 (U-Net/SegFormer-B0 6-class), Dynamic World baseline comparison; model cards |
| **Dependencies** | P3 data; analyst time |
| **Risks** | Label quality; class F (fill) under-represented; MPS op gaps |
| **Exit criteria** | Per-class IoU reported with confidence intervals on spatially blocked test; decision recorded whether learned model beats indices enough to justify complexity |

## Phase 5 — Temporal change detection (≈ 6 weeks)
| | |
|---|---|
| **Deliverables** | Harmonic/break detection; persistence state machine; seasonal filter; zone classification; scoring; Exp-3/4/7 results; threshold selection at a stated alert budget |
| **Dependencies** | P4 |
| **Risks** | Too many false alerts at useful recall; insufficient history for some assets |
| **Exit criteria** | On retrospective eval (2023–2025): event-level P/R and *false alerts per 100 assets per month* reported; operating point chosen jointly with department (if engaged) |

## Phase 6 — Pilot dashboard (≈ 8 weeks, starts mid-P3)
| | |
|---|---|
| **Deliverables** | FastAPI backend; MapLibre web app (map, filters, asset page, before/after swipe, alert queue); TiTiler + Martin; Keycloak RBAC; PDF dossier; monthly district report |
| **Dependencies** | P2 schema; P5 outputs for real alerts (mock earlier) |
| **Risks** | Scope creep; UI for non-GIS users |
| **Exit criteria** | AC-1, AC-3, AC-5 (D3 §13) pass; usability test with ≥ 3 target-like users; median desk-triage time measured |

## Phase 7 — Human verification & alerting (≈ 6 weeks)
| | |
|---|---|
| **Deliverables** | Alert lifecycle + SLA; notifications (email; SMS via approved gateway); field PWA with offline tiles & photo capture; label feedback loop; Tier B hi-res request workflow |
| **Dependencies** | P6; government user accounts; field staff availability |
| **Risks** | Field staff adoption; connectivity; photo spoofing |
| **Exit criteria** | End-to-end dry run: alert → field → decision → closure on ≥ 10 test alerts with complete audit trail |

## Phase 8 — Pilot evaluation (≥ 3 monthly cycles, ≈ 14 weeks)
| | |
|---|---|
| **Deliverables** | Live monthly cycles; pilot metrics report (D8 §8.6); cost-per-asset measured; recommendations for scale-up |
| **Dependencies** | **Department participation** (reviewers, field verification) — *not assumed* |
| **Risks** | Low engagement → no ground truth; few real events in pilot window (statistical power) |
| **Exit criteria** | Success criteria in D8 §8.7 met or explicitly failed with documented reasons; go/no-go for scale |

## Phase 9 — Statewide scaling (≈ 6 months, phased by district)
| | |
|---|---|
| **Deliverables** | All TGRAC-mapped waterbodies onboarded (≈ 38k); govt-land module if parcel data provided; production hosting (SDC/MeghRaj); security audit; SOPs & training; SLA-backed support |
| **Dependencies** | Procurement/contract; hosting; data-sharing MoU |
| **Risks** | Alert volume exceeds field capacity; imagery budget; staff turnover; model drift across regions |
| **Exit criteria** | Statewide monthly cycle within NFR-1 for 3 consecutive months; alert budget respected per district; uptime NFR-4; CERT-In empanelled auditor sign-off |

## Cross-cutting workstreams
- **Stakeholder engagement:** identify sponsor (U1) during P1; aim for a named nodal officer by end of P2.
- **Legal/policy:** confirm buffer rules (GO text), definition of encroachment classes, admissibility of satellite evidence.
- **Security & compliance:** threat model at P3; audit at P9.
- **Documentation & handover:** model cards, data dictionary, runbooks from P3 onward.

## Critical path
`Sponsor identified → pilot area agreed → (optional) FTL/govt-land data shared → reviewers assigned → 3 monitoring cycles`. Engineering can proceed on public data up to the end of P6 without government inputs; **P8 cannot succeed without department reviewers and field verification**.
