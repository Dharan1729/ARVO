# Deliverable 1 — Problem Understanding

> Legend used across all documents
> - **[FACT]** verified from a cited source or measured by our probe scripts (`research/`).
> - **[OFFICIAL]** stated in the challenge text.
> - **[PROPOSED]** our requirement / design proposal — *not* asked for by the government.
> - **[ASSUMPTION]** believed true, needs validation. **[HYPOTHESIS]** testable claim we intend to test.
> - **[UNKNOWN]** could not be established.

Access date for all web sources: 2026-11-06 unless noted.

---

## 1.1 The official challenge — restated accurately

| Item | Content | Status |
|---|---|---|
| Title | Protecting Lakes and Government Land | [OFFICIAL] |
| Owner | Government of Telangana (via the Telangana Innovation / TISC challenge on `tisc.talentfarm.ai`) | [OFFICIAL] |
| Domain tags | Change Detection · Satellite Imagery · Engineering · Geospatial Technology | [OFFICIAL] |
| Statement | "The government is looking for a satellite-based monitoring solution to monitor lakes and government lands, identify new encroachments, and generate monthly alerts." | [OFFICIAL] |
| Advertised benefits | Contract opportunities, real-world pilot, government networking, summit showcase, mentorship/investor access | [OFFICIAL] — *platform benefits, not procurement commitments* |

**Verification caveat [FACT]:** the problem-statement page (`login required`) is behind a login; an unauthenticated fetch returns only the sign-in page. The statement above is quoted from that page and could not be re-read without signing in. Any additional details on the gated page (evaluation criteria, timelines, data provided by the department, the sponsoring department's name) are **[UNKNOWN]** to this analysis. **Action:** the team should copy the full gated page (including FAQs, submission format, judging rubric) into `docs/` before final submission.

### What the official statement actually asks for — and only that

Decomposing the single sentence:

1. **"satellite-based monitoring solution"** → primary sensing modality is satellite imagery. It does not exclude other inputs (records, field verification) but satellite must be central.
2. **"monitor lakes and government lands"** → two asset classes. *Lakes* is likely to be read broadly in Telangana usage (cheruvu, kunta, tank, pond — see 1.4). *Government lands* is not defined.
3. **"identify new encroachments"** → the output is a *change* signal ("new"), not a one-time inventory of historic encroachment. "Encroachment" is a legal/administrative concept, not a land-cover class.
4. **"generate monthly alerts"** → a recurring cadence (monthly) and an *alert* product (notification to someone). It does not specify recipients, format, or follow-up workflow.

Everything else (dashboards, review workflows, audit trails, FTL/buffer logic, field apps, reports) is **[PROPOSED]** in this pack.

## 1.2 Intended outcome (interpretation)

**[PROPOSED interpretation]** The government wants to **reduce the delay between an encroachment starting and an official knowing about it**, so that action can be taken while the encroachment is still small, cheap to reverse, and before it becomes entrenched (built, occupied, sold). Evidence that this is the real pain point:

- **[FACT]** TGRAC's Waterbodies Status layer classifies 13,473 of 37,892 mapped waterbodies (35.6 %) as partially or totally encroached in 2023. Its layer 30 "Water Bodies – Disappeared" holds the 662 that are totally built over, many of which were already mapped before 1970 (WBCP field). These are losses recorded *after the fact*, often decades later. (Measured, `research/outputs/quality_summary.md`.)
- **[FACT]** HYDRAA (Hyderabad Disaster Response and Asset Protection Agency, created 2024) is reclaiming encroached lake land and has used NRSC imagery to reconstruct historical change for cases such as Durgam Cheruvu, where press reports put the lake at ~160 acres originally vs ~116 acres now ([NewsMeter](https://newsmeter.in/hyderabad/durgam-cheruvu-shrinks-from-160-to-116-acres-hydraa-clears-5-acres-of-illegal-encroachments-760624), [Deccan Chronicle](https://www.deccanchronicle.com/southern-states/telangana/hydraa-uses-nrsc-satellite-data-to-track-lost-lakes-and-reclaim-1350-acres-of-public-land-1943647)). Retrospective forensic use exists; *prospective, routine* monitoring is the gap.

## 1.3 Three different questions that must not be conflated

| Level | Question | Can satellite answer it? | Who decides |
|---|---|---|---|
| **L1 Physical change** | Did the land surface change here between t₀ and t₁ (water→soil, soil→built, vegetation cleared, fill/dumping)? | **Yes**, within resolution limits. | Algorithm (with QA) |
| **L2 Potentially unauthorised change** | Did that change occur *inside a protected geometry* (mapped waterbody, notified FTL, buffer zone, government parcel) and is it of a type that is not expected there (e.g. construction, landfill, plotting, not seasonal drawdown or permitted works)? | **Partly.** Needs reliable reference boundaries + context (permits, sanctioned works, seasonal behaviour). | Algorithm proposes, analyst triages |
| **L3 Legal encroachment** | Is a person occupying/using land they have no right to, in violation of a specific law/notification? | **No.** Requires title/revenue records, notified boundaries with legal force, survey/demarcation, notice-and-hearing. | Revenue / Irrigation / HMDA / HYDRAA / courts |

**Design consequence [PROPOSED]:** the system emits *L2 "suspected change" alerts with evidence*, never "encroachment confirmed". L3 status is recorded only after a human authority's decision is entered into the system.

## 1.4 Explicit vs unknown

### Explicitly stated
- Satellite-based; lakes and government lands; new encroachments; monthly alerts. [OFFICIAL]

### Unknown (must be resolved with the sponsoring department)

| # | Unknown | Why it matters |
|---|---|---|
| U1 | **Which department sponsors the challenge** (Irrigation & CAD? Revenue/CCLA? MA&UD/HMDA? HYDRAA? ITE&C?) | Determines asset inventory, legal boundary source, alert recipients, procurement path. |
| U2 | **Geographic scope** — statewide, HMDA region, ORR, or a pilot district | Changes the problem from ~3,000 notified lakes (HMDA portal, measured 2,980) to ~38,000 mapped tanks (TGRAC) or ~64,000 census waterbodies (Jal Dharohar). |
| U3 | **Definition of "government land"** — assigned lands, poramboke, shikam, gairan, forest, endowment, municipal, ceiling surplus? | No statewide public dataset of government parcels found (see D2). This may be the single largest blocker. |
| U4 | **Which boundary has legal force** — FTL notification, revenue survey (shikam) boundary, TGRAC mapped polygon? | Determines what "inside" means for alerting. |
| U5 | **Will the government provide imagery** (NRSC/Cartosat via govt-user free access, existing commercial licences, drone/LiDAR surveys)? | Decides whether small-structure detection is feasible. |
| U6 | **Alert recipients and action SLAs** | Determines workflow, notification channels, escalation. |
| U7 | **Deployment constraints** (State Data Centre, MeghRaj cloud, data-localisation, security audit/CERT-In empanelment) | Architecture and cost. |
| U8 | **Minimum detectable encroachment** the department cares about (a hut? a compound wall? 1 acre of fill?) | Drives resolution and cost by orders of magnitude. |
| U9 | **Evaluation criteria for the challenge** (gated page) | Determines what to demo. |
| U10 | **Existing systems** (TGRAC TIS, HMDA lakes portal, HYDRAA portal launched Sept 2026, Bhu Bharati) and whether to integrate or replace | Avoid duplicating government systems; integration is more credible. |

## 1.5 Likely stakeholders and operational context

Evidence grade: **E** = evidence found that the body has a role; **A** = assumed.

| Stakeholder | Plausible role | Evidence |
|---|---|---|
| **Irrigation & CAD Department** (minor irrigation tanks) | Custodian of tanks; FTL determination with Revenue | E — Jal Dharohar census lists "State WRD/State Irrigation" as owner of 36,114 of 64,055 Telangana waterbodies (measured); Deccan Chronicle explainer says FTL "should be measured and certified by the Irrigation Department and Revenue Department" ([DC](https://www.deccanchronicle.com/southern-states/telangana/hydraa-demolitions-all-you-want-to-know-about-ftl-buffer-zone-1819329)). |
| **Revenue Department / CCLA** (Bhu Bharati) | Land records, government land, survey numbers, demarcation | E — Bhu Bharati RoR Act 2025 replaced Dharani ([secondary](https://www.egovtschemes.com/?p=17381)); A for alert ownership. |
| **HMDA – Lakes Division** | FTL & buffer notification for lakes in HMDA area | E — lakes.hmda.gov.in lists 2,980 lakes with preliminary notification dates; 1,352 with final notification (measured). |
| **HYDRAA** | Enforcement / reclamation of lakes, nalas, public land in core urban region | E — demolition and reclamation actions; uses NRSC imagery; launched public FTL-check portal Sept 2026 ([Siasat](https://www.siasat.com/hydraa-launches-portal-to-check-ftl-before-buying-homes-3540671/)). |
| **TGRAC** (Telangana Remote Sensing Applications Centre) | State remote-sensing agency; publishes Tank Information System | E — hosts the ArcGIS services analysed. Likely technical counterpart / potential data partner. |
| **GHMC / ULBs / Gram Panchayats** | Building permissions; owners of some waterbodies | E (ownership in census: Panchayat 11,338; Municipal 438); A for workflow. |
| **District Collectors / Lake Protection Committees** | District-level enforcement and convergence | A — Lake Protection Committees exist in some states; not verified for Telangana. |
| **NRSC / ISRO** | Imagery and DEM provider; technical advisor | E — HYDRAA uses NRSC data incl. 2006 DEM ([NewsMeter](https://newsmeter.in/hydraa/nrsc-satellite-data-helping-hydraa-identify-lake-boundaries-prevent-encroachments-in-hyderabad-764543)). |
| **Survey of India** | Ground survey / boundary support | E — HYDRAA "ropes in Survey of India" for FTL/buffer determination ([South First](https://thesouthfirst.com/telangana/hydraa-ropes-in-survey-of-india-to-determine-ftl-buffer-zones-of-hyderabad-lakes/)). |
| **Courts / NGT** | Drive deadlines for notification and enforcement | E — Telangana HC directions to HMDA on notifications; NGT OA 156/2016 status report on Ameenpur ([NGT](https://www.greentribunal.gov.in/sites/default/files/news_updates/Status%20Report%20in%20OA%20No%20156%20of%202016(SZ).pdf)). |

**Operational context [ASSUMPTION]:** two very different regimes exist:
1. **Urban/peri-urban (HMDA/ORR, ~3,000 lakes):** high land value, intense construction pressure, notified FTL/buffers exist for a subset, an active enforcement agency (HYDRAA). Encroachments are typically *fill + compound walls + buildings*, small in area but high in value.
2. **Rural (rest of state, tens of thousands of minor-irrigation tanks):** encroachment is predominantly *agricultural* (cultivation of the tank bed/foreshore as water recedes) and gradual. TGRAC's own status vocabulary already distinguishes "Encroached – Agriculture" vs "Encroached – Built-up".

These two regimes need different detection logic, resolution, and alert thresholds (see D4/D5).

## 1.6 Assumptions requiring validation

| # | Assumption | How to validate | Owner |
|---|---|---|---|
| A1 | "Lakes" includes tanks, kuntas, cheruvus, ponds, not only HMDA-notified lakes | Ask sponsoring dept | Team → dept |
| A2 | Monthly cadence means "a monthly report/alert batch", not "detect within 30 days of start" | Ask | Team → dept |
| A3 | Government will share boundary data it holds (FTL shapefiles, TIS layers in native form, govt-land parcels) for a pilot under NDA/MoU | Formal data request | Dept |
| A4 | TGRAC TIS waterbody polygons are a reasonable *mapped* baseline (not legal) | Field check of a sample + compare to HMDA FTL PDFs | Team |
| A5 | A suspected-change alert is valuable even when it cannot distinguish legal vs illegal | Pilot users rate usefulness | Pilot |
| A6 | Free 10 m imagery can detect the encroachment types that matter in rural areas (agricultural ingress, fill), but not small structures | Experiment (D5) | Team |
| A7 | Government users can obtain Cartosat-3 / high-res imagery at no cost as "Government Entities" via Bhoonidhi | Confirm with NRSC; [secondary evidence](https://bhoonidhi.nrsc.gov.in/bhoonidhi_resources/help/newsletters/Bhoonidhi%20Newsletter%20May-Aug%202022.pdf) suggests "free for Government users" | Dept + NRSC |
| A8 | Field inspection capacity exists to verify N alerts/month | Ask; size alert budget to it | Dept |
| A9 | Satellite evidence + human verification is administratively admissible as a trigger for notice | Ask legal/Revenue | Dept |

## 1.7 Problem framing summary

**[PROPOSED]** The deliverable is not "an encroachment detector". It is a **change-surveillance and case-management system for protected land**, whose core outputs are (a) a defensible inventory of *what* is protected and *where its boundary comes from*, (b) a monthly prioritised list of *suspected adverse changes* inside/adjacent to those boundaries with visual evidence, and (c) a tracked human decision on each one. The model is one component; data provenance, boundary semantics, and the review workflow determine whether it is useful.
