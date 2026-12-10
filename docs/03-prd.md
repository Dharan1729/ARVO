# Deliverable 3 — Product Requirements Document

**Working name:** *Lake & Land Watch* — Protected Land & Waterbody Change Surveillance (working title)
**Version:** 0.1 (discovery) · **Date:** 2026-11-06 · **Status:** Draft for validation with sponsoring department

Tag convention: **[OFFICIAL]** = in the challenge statement. **[PROPOSED]** = our requirement. Every requirement row below carries one of these tags. Priority: **P0** = pilot-critical, **P1** = needed for production, **P2** = later.

---

## 1. Product vision

**[PROPOSED]** Give every protected waterbody and government parcel in Telangana a *watchman that never sleeps*: a monthly, evidence-backed record of what changed on and around it, routed to the official responsible for it, with each suspected encroachment tracked from first detection to a recorded decision.

Vision statement: *"No encroachment on a protected lake or government parcel should go unnoticed for more than one monitoring cycle, and every alert should arrive with enough evidence for an official to decide what to do next."*

## 2. Problem definition

- **[OFFICIAL]** Monitor lakes and government lands via satellite, identify new encroachments, generate monthly alerts.
- **[PROPOSED] Refined problem:** Encroachments are discovered late (often years later — TGRAC's "Disappeared" layer documents losses across 1940s–2020s), when reversal is expensive and contested. Officials lack (a) a single trustworthy list of protected geometries with known provenance, (b) a routine signal of new change inside them, and (c) a trail of evidence that supports administrative action.

## 3. Goals and non-goals

### Goals
| ID | Goal | Tag |
|---|---|---|
| G1 | Detect new physical changes indicative of possible encroachment on monitored waterbodies and government land, monthly | [OFFICIAL] |
| G2 | Deliver monthly alerts | [OFFICIAL] |
| G3 | Maintain a canonical, provenance-tracked registry of monitored assets and their boundaries (mapped, FTL, buffer, cadastral) | [PROPOSED] |
| G4 | Attach interpretable evidence (before/after imagery, change polygon, metrics) to every alert | [PROPOSED] |
| G5 | Support human triage, field verification, and decision recording with a full audit trail | [PROPOSED] |
| G6 | Keep false-alert load within the field-verification capacity of the department | [PROPOSED] |
| G7 | Escalate to high-resolution imagery only where low-cost screening indicates need | [PROPOSED] |

### Non-goals
| ID | Non-goal | Rationale |
|---|---|---|
| NG1 | Determining legal title or declaring an encroachment legally established | L3 requires revenue/legal process (D1 §1.3). |
| NG2 | Fixing or re-notifying FTL / buffer boundaries | Statutory function of Irrigation/Revenue/HMDA; system *consumes* them. |
| NG3 | Issuing notices or enforcement orders | Administrative function; system *records* them. |
| NG4 | Real-time (daily) detection | Monthly is the official cadence; optical revisit and cloud make daily infeasible anyway. |
| NG5 | Detecting individual small structures statewide from free imagery | Physically infeasible at 10 m (D5). Handled via targeted high-res tier. |
| NG6 | Public-facing citizen portal in v1 | HYDRAA/HMDA portals already serve citizens; risk of publishing unverified accusations. (Citizen *reporting* is a P2 candidate.) |
| NG7 | Water-quality, siltation, or hydrological modelling | Out of scope; possible platform extension. |

## 4. Stakeholders
See D1 §1.5 for evidence grades. Summary of roles in the product:

| Stakeholder | Product role |
|---|---|
| Sponsoring department (TBD — U1) | Product owner, alert consumer, decision authority |
| Irrigation & CAD (district EE/DEE/AE) | Asset custodian for tanks; reviewer/field verifier |
| Revenue (Collector, RDO, Tahsildar, Mandal Surveyor) | Govt-land custodian; demarcation; L3 decision |
| HMDA Lakes / HYDRAA | FTL/buffer authority & enforcement in HMDA/core region |
| TGRAC | Technical partner, data provider, possible operator |
| NRSC | Imagery provider (Cartosat/LISS-IV), DEM |
| Department IT / NIC / State Data Centre | Hosting, security, SSO |

## 5. User personas

| Persona | Context | Needs | Pain today |
|---|---|---|---|
| **P1 Administrator** (state nodal IT/GIS officer) | Manages users, jurisdictions, data sources, schedules | Configure districts/roles, approve boundary imports, monitor pipeline health | No single system; data in silos |
| **P2 GIS Analyst** (TGRAC / dept GIS cell) | Desktop GIS skills; validates boundaries and model output | Reconcile sources, edit/approve asset boundaries, inspect raw imagery, tune thresholds, QA alerts | Manual comparison of imagery; inconsistent layers |
| **P3 Monitoring Officer** (district-level, e.g. DEE Irrigation / Dy. Collector) | Non-GIS, office-based, responsible for a district/mandal | Monthly prioritised list, clear before/after evidence, one-click assign to field | Learns of encroachments from complaints/press |
| **P4 Field Inspector** (AE Irrigation / Mandal Surveyor / VRO-equivalent) | Mobile, intermittent connectivity, Telugu-first | Navigate to site, see what to check, capture geotagged photos + notes offline | Vague complaints, no coordinates |
| **P5 Department Reviewer** (EE / RDO) | Approves findings | Consolidated case: detection + field report; approve/reject/escalate | Paper files |
| **P6 Senior Decision-Maker** (Secretary / Collector / HYDRAA Commissioner) | Strategic | District scorecards, trends, backlog ageing, outcomes | No metrics |

## 6. User journeys

### J1 — Asset onboarding (P1, P2) [PROPOSED]
1. Admin registers data sources (TGRAC TIS, HMDA FTL digitisations, dept shapefiles).
2. Ingestion job imports source records as **source features** (immutable, versioned).
3. Reconciliation job proposes matches between source features → **canonical assets** (D6), with match scores.
4. GIS Analyst reviews low-confidence matches and conflicts (e.g. TGRAC polygon vs HMDA FTL differ by >20%), accepts/edits.
5. For each asset, the analyst designates the **monitoring geometry** (which boundary governs alerts: notified FTL > revenue shikam > mapped polygon) and the buffer rule.
6. Asset becomes "Monitored". A baseline is computed (D4 §4.9).

### J2 — Monthly monitoring cycle (system → P3)
1. Day 1–N of month: acquisitions ingested continuously as they appear (Sentinel-2/1, others).
2. Monthly close (e.g. 5th of next month): change engine evaluates all monitored assets against baseline using all valid observations in window.
3. Candidate changes pass rule filters (inside/adjacent geometry, min area, persistence, not explained by seasonal water behaviour).
4. Candidates scored and ranked → **alerts** created with evidence package.
5. Optional: top-priority alerts triggered for high-res imagery tasking/archive purchase (Tier B).
6. Monthly report generated per district + notifications sent (email/SMS/in-app).

### J3 — Triage & verification (P3, P2, P4, P5)
```
NEW → TRIAGED(desk) → { DISMISSED (reason) | NEEDS_HIRES | ASSIGNED_FIELD }
ASSIGNED_FIELD → FIELD_VERIFIED → { NOT_ENCROACHMENT | SUSPECTED_ENCROACHMENT | AUTHORISED_WORK }
SUSPECTED_ENCROACHMENT → REFERRED (to Revenue/HYDRAA/Irrigation legal) → ACTION_RECORDED → CLOSED
Any → MERGED (duplicate of alert X)
```
Every transition records actor, time, reason, attachments (audit).

### J4 — Escalation (P5 → P6)
Alerts above severity threshold, or ageing beyond SLA, auto-escalate; senior dashboard shows backlog by district.

### J5 — Retrospective evidence (P2, P5)
For an asset under dispute, generate a **timeline dossier**: all acquisitions, water extent per date, detected changes, decisions — exportable as PDF with image provenance.

## 7. Functional requirements

### 7.1 Asset registry
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-A1 | Store monitored lakes/waterbodies | [OFFICIAL] (implied by "monitor lakes") | P0 |
| FR-A2 | Store monitored government land parcels | [OFFICIAL] (implied) | P1 — *data availability blocker (D2)* |
| FR-A3 | Each asset may have multiple boundary geometries, each typed (MAPPED, FTL_NOTIFIED, FTL_PRELIM, BUFFER, CADASTRAL_SHIKAM, GOVT_PARCEL, OBSERVED_MAX_WATER) and each linked to a source record with provenance (source, layer, record id, retrieval date, legal reference) | [PROPOSED] | P0 |
| FR-A4 | Designate one boundary as the *governing* geometry for alerting per asset, with justification | [PROPOSED] | P0 |
| FR-A5 | Reconciliation of multiple sources into canonical assets with match confidence and human approval for ambiguous cases | [PROPOSED] | P0 |
| FR-A6 | Admin hierarchy (district, mandal, village, ULB) via spatial join; recompute on boundary change | [PROPOSED] | P0 |
| FR-A7 | Versioned geometry edits (never overwrite; supersede) | [PROPOSED] | P0 |
| FR-A8 | Import of digitised FTL/buffer maps (from HMDA scanned PDFs via georeferencing, or dept shapefiles) | [PROPOSED] | P1 |
| FR-A9 | Buffer generation per configurable rule (e.g. 30 m for ≥10 ha, 9 m otherwise — *to be confirmed against GO text*) flagged as DERIVED, distinct from NOTIFIED buffers | [PROPOSED] | P0 |

### 7.2 Imagery ingestion & processing
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-I1 | Use satellite imagery as primary sensing input | [OFFICIAL] | P0 |
| FR-I2 | Automatically discover and ingest Sentinel-2 L2A over monitored AOIs | [PROPOSED] | P0 |
| FR-I3 | Ingest Sentinel-1 GRD (all-weather backup, water extent) | [PROPOSED] | P1 |
| FR-I4 | Ingest government-provided or purchased high-resolution imagery (Cartosat-3, LISS-IV, commercial) on demand, per AOI | [PROPOSED] | P1 |
| FR-I5 | Per-pixel quality masking (cloud, shadow, cirrus, nodata) recorded per acquisition per asset | [PROPOSED] | P0 |
| FR-I6 | Store analysis-ready clips/COGs and full acquisition metadata in a STAC catalogue | [PROPOSED] | P0 |
| FR-I7 | Co-registration check between acquisitions; reject or flag misregistered pairs | [PROPOSED] | P1 |

### 7.3 Change detection & alerting
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-C1 | Identify *new* changes (relative to an established baseline), not pre-existing state | [OFFICIAL] ("new encroachments") | P0 |
| FR-C2 | Generate alerts on a monthly cycle | [OFFICIAL] | P0 |
| FR-C3 | Change classes at minimum: water→non-water (persistent), vegetation/soil→built/impervious, earth fill/dumping, clearing/levelling, new access roads/plotting (high-res tier) | [PROPOSED] | P0/P1 |
| FR-C4 | Spatial context per change: inside governing geometry / inside buffer / within X m outside / unrelated | [PROPOSED] | P0 |
| FR-C5 | Seasonal discrimination: water-extent loss within historically observed seasonal range is not alerted as encroachment unless accompanied by surface-material change | [PROPOSED] | P0 |
| FR-C6 | Persistence rule: candidate must be observed in ≥ k valid observations (configurable) before becoming an alert, with "provisional" state for k=1 high-severity | [PROPOSED] | P0 |
| FR-C7 | Confidence score + severity score (area, location, class, asset value) and ranking | [PROPOSED] | P0 |
| FR-C8 | Deduplication: a growing change at the same location updates an existing open alert rather than creating a new one | [PROPOSED] | P0 |
| FR-C9 | "No usable observation" status per asset per month must be reported explicitly (not silently treated as no change) | [PROPOSED] | P0 |
| FR-C10 | Configurable alert budget per district per month (top-N) | [PROPOSED] | P1 |

### 7.4 Review, field verification, case management
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-R1 | Alert lifecycle per J3 with mandatory reason codes on dismissal | [PROPOSED] | P0 |
| FR-R2 | Assign alert to user/role by jurisdiction; SLA timers | [PROPOSED] | P0 |
| FR-R3 | Mobile (PWA/Android) field verification: navigation, offline map tiles of alert area, geotagged & timestamped photos, checklist, notes, signature | [PROPOSED] | P1 |
| FR-R4 | Reviewer feedback labels flow back to model training set | [PROPOSED] | P1 |
| FR-R5 | Referral to external authority with export package | [PROPOSED] | P1 |

### 7.5 Dashboard
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-D1 | Statewide map with asset footprints coloured by status (monitored, open alert, no-observation) | [PROPOSED] | P0 |
| FR-D2 | Filters: district, mandal, village, ULB, asset type, alert status, severity, date | [PROPOSED] | P0 |
| FR-D3 | Search by waterbody name (English/Telugu), Lake ID, TGRAC ID, survey number | [PROPOSED] | P0 |
| FR-D4 | Asset page: all boundaries with provenance, water-extent time series chart, alert history, documents | [PROPOSED] | P0 |
| FR-D5 | Before/after viewer: swipe & side-by-side, with change polygon overlay, acquisition dates & sensor shown | [PROPOSED] | P0 |
| FR-D6 | Alert queue view with ranking, bulk triage | [PROPOSED] | P0 |
| FR-D7 | Senior dashboard: alerts by district, outcome rates, ageing, area protected | [PROPOSED] | P1 |
| FR-D8 | Exports: PDF dossier per alert/asset, monthly district report PDF, CSV/GeoJSON/Shapefile/KML | [PROPOSED] | P0 (PDF, GeoJSON), P1 rest |
| FR-D9 | Telugu and English UI | [PROPOSED] | P1 |

### 7.6 Reporting
| ID | Requirement | Tag | Pri |
|---|---|---|---|
| FR-P1 | Monthly report per district: new alerts, status changes, assets without usable observations, closed cases | [OFFICIAL] (monthly alerts) + [PROPOSED] format | P0 |
| FR-P2 | Statewide monthly summary for senior officials | [PROPOSED] | P1 |

## 8. Non-functional requirements

| ID | Category | Requirement | Tag |
|---|---|---|---|
| NFR-1 | Timeliness | Monthly alert batch published within **7 days** of month close (configurable) | [PROPOSED] |
| NFR-2 | Scale | Support ≥ 100,000 monitored assets statewide (≈ 38k TGRAC tanks + 64k census points + govt parcels) and ~112,000 km² state area | [PROPOSED] |
| NFR-3 | Processing cost | Statewide Sentinel-2 monthly run must be executable on CPU-only infrastructure; GPU only for model inference on candidates / high-res tiles | [PROPOSED] |
| NFR-4 | Availability | Dashboard 99.5 % monthly (office hours critical); pipeline is batch — retries acceptable | [PROPOSED] |
| NFR-5 | Reproducibility | Any alert can be regenerated bit-for-bit from stored inputs + pipeline version + model version | [PROPOSED] |
| NFR-6 | Data sovereignty | All data stored in India; deployable on State Data Centre / MeghRaj-empanelled cloud | [PROPOSED] |
| NFR-7 | Security | RBAC with jurisdictional scoping; SSO (state IdP / Parichay if mandated); TLS; encryption at rest; OWASP ASVS L2; CERT-In audit before go-live | [PROPOSED] |
| NFR-8 | Usability | Monitoring officer can triage an alert in < 2 min median using evidence page alone (measure in pilot) | [PROPOSED] |
| NFR-9 | Mobile | Field app works offline for a full day; sync on reconnect | [PROPOSED] |
| NFR-10 | Accessibility | WCAG 2.1 AA for web; GIGW 3.0 compliance if hosted as a government site | [PROPOSED] |
| NFR-11 | Interoperability | OGC WMS/WFS or OGC API Features for asset/alert layers so TGRAC/HMDA systems can consume | [PROPOSED] |
| NFR-12 | Retention | Evidence and audit retained ≥ 10 years (to match land-dispute timelines; confirm with dept records policy) | [PROPOSED] |

## 9. Data requirements
(Detailed source assessment in D2.)

| Data | Needed for | Minimum for pilot | Source candidates | Availability |
|---|---|---|---|---|
| Waterbody mapped boundaries | Registry, monitoring geometry | Pilot AOI | TGRAC TIS L29/L34; TGIIC BaseLayers L14 | **Public, queryable** (measured) |
| Notified FTL / buffer boundaries | Governing geometry | Pilot lakes | HMDA lakes portal (scanned PDFs); HYDRAA/Irrigation shapefiles | **Scanned only publicly**; vectors require govt |
| Government land parcels | Govt-land monitoring | Pilot villages | Bhu Bharati / CCLA / Survey dept | **Not publicly bulk-accessible**; requires govt |
| Administrative boundaries | Routing, filters | Pilot districts | TGRAC TIS L5–L10 | Public, queryable |
| Optical imagery 10 m | Screening | 2017→now | Sentinel-2 L2A | Free, open |
| SAR | Cloud-season water extent | 2017→now | Sentinel-1 GRD; NISAR L-band (2025→) | Free, open |
| High-res imagery ≤ 1 m | Verification, small structures | Selected sites | Cartosat-3 (Bhoonidhi), commercial | Govt-free (to confirm) / priced |
| DEM | FTL reasoning, fill detection | Pilot | NRSC CartoDEM / Copernicus DEM 30 m | Open (30 m); finer from govt |
| Labels | Training/eval | ≥ several hundred change events | TGRAC WBS_2011→2023 status; Jal Dharohar encroached flag; own annotation; pilot reviews | Partly public |

## 10. Alert and review workflow

### Alert content (evidence package) [PROPOSED]
- Asset identity (canonical ID, names, all source IDs) and jurisdiction.
- Governing geometry used + its provenance and legal status (e.g. "FTL – HMDA final notification 2024-xx-xx, digitised from PDF by analyst X, georef RMSE 6 m").
- Change polygon(s), area (m²), location class (inside FTL / buffer / adjacent), change class, confidence, severity.
- Before / after image chips (true colour + relevant index), acquisition IDs, dates, sensor, cloud %.
- Time series plot (water extent, built index) over 24 months.
- Persistence count and first-seen date.
- Pipeline version, model version, parameter set hash.
- "Not a legal determination" disclaimer.

### Severity (initial heuristic — to be calibrated in pilot) [HYPOTHESIS]
`severity = f(location_class, change_class, area, persistence, asset_priority)`; e.g. *built/fill inside notified FTL, ≥ 200 m², persisted ≥ 2 obs* = **High**; *agricultural ingress in dry season within seasonal range* = **Info/no alert**.

### Routing [PROPOSED]
Asset → jurisdiction (district/mandal/ULB) → role mapping table (configurable per department) → assignee. HMDA-region assets optionally co-routed to HMDA Lakes / HYDRAA.

## 11. Dashboard requirements
Covered in 7.5; wireframe sketch:

```
┌───────────────────────────────────────────────────────────────────────────┐
│ District ▾  Mandal ▾  Status ▾  Severity ▾  Month ▾   [Search lake/ID/Sy.No]│
├───────────────┬───────────────────────────────────────────────────────────┤
│ ALERT QUEUE   │                MAP (MapLibre)                              │
│ #  Sev Asset  │   assets (outline by boundary type), alert pins,           │
│ 1  H  Erra C. │   change polygons, basemap / S2 mosaic / hi-res toggle     │
│ 2  H  ...     │                                                            │
│ 3  M  ...     ├───────────────────────────────────────────────────────────┤
│ ...           │ EVIDENCE: [before 2026-02-14 S2] ⇆ [after 2026-10-03 S2]  │
│               │ change 1,420 m² inside FTL(final, HMDA) · conf .81 · seen 3│
│ [Bulk triage] │ water-extent sparkline · [Assign field] [Dismiss▾] [Hi-res]│
└───────────────┴───────────────────────────────────────────────────────────┘
```

## 12. Security & audit requirements [PROPOSED]
| ID | Requirement |
|---|---|
| SA-1 | Roles: Admin, GIS Analyst, Monitoring Officer, Field Inspector, Reviewer, Senior Viewer, Auditor (read-only all), API client. Permissions scoped by jurisdiction. |
| SA-2 | Append-only audit log of every state change (who, what, when, before/after, IP/device), hash-chained for tamper evidence. |
| SA-3 | Raw imagery & derived evidence stored immutably (object-lock / WORM bucket) with checksums recorded in DB. |
| SA-4 | Field photos: EXIF + device GPS + server receipt time; flag if photo location > 100 m from alert. |
| SA-5 | No PII beyond officials' identities in v1; if owner names are imported from land records, restrict by role and log access. |
| SA-6 | Model registry: every model version with training data snapshot hash, metrics, approval record. |
| SA-7 | Exported dossiers carry a verification code resolvable in the system. |

## 13. Acceptance criteria (pilot release)
| ID | Criterion |
|---|---|
| AC-1 | All pilot assets in registry with ≥1 typed boundary + provenance; governing geometry designated for 100 %. |
| AC-2 | Monthly batch produced for ≥ 3 consecutive months without manual pipeline intervention. |
| AC-3 | Every alert has a complete evidence package (fields in §10); random audit of 20 alerts finds 0 missing fields. |
| AC-4 | Every asset-month has an explicit observation status (observed / partially / none). |
| AC-5 | Lifecycle transitions enforced; audit log reproduces full history of any alert. |
| AC-6 | Retrospective test: on a held-out set of known historical change events (from TGRAC 2011→2023 transitions + analyst-labelled events) the system meets the recall/precision targets agreed in pilot design (D8) — targets are **set after baseline experiments**, not assumed. |
| AC-7 | Users complete J3 for 10 alerts in a moderated session; median desk-triage time recorded. |

## 14. Success metrics

| Metric | Type | Definition |
|---|---|---|
| **Precision@review** | Outcome | Share of alerts that field/desk verification confirms as *real physical change of the claimed type* |
| **Actionable rate** | Outcome | Share of alerts judged worth referral (suspected encroachment) |
| **Recall on known events** | Model | Share of independently-known new encroachments in pilot area that were alerted within ≤ 2 cycles |
| **Detection latency** | Outcome | Median days from first evidence in imagery to alert |
| **Reviewer hours per actionable alert** | Efficiency | Total triage+field hours / actionable alerts |
| **Coverage** | Operational | Share of monitored assets with ≥1 usable observation that month |
| **Decision closure** | Adoption | Share of alerts reaching a recorded decision within SLA |
| **Area under protection** | Impact (lagging) | Ha of protected land where encroachment was halted/reversed after alert (requires department reporting) |

Note: no target values are asserted here; they will be set in the pilot charter after the baseline experiments (D5, D8).
