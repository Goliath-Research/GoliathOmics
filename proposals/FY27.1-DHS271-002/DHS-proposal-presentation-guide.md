# DHS SBIR 27.1 — Topic DHS271-002 — Phase I Proposal Guide for Goliath Research Inc.

Updated **21 Dec 2026 (ET)** for David Izada Rodriguez. Nothing was submitted, registered, or sent.

This revision replaces the 8 Dec pre-solicitation drafts. Two things changed: the **final solicitation is open**, and **GoliathOmics now ships a bacterial Nanopore methylome pack**. The leftover file `docs/architecture/nanopore-bacterial-methylome-plan.md` still says “not yet implemented”; ignore that status line and use the inventory in `DHS-capability-inventory.md`.

> **Source.** Official rules below are from *FY 27.1 SBIR Solicitation_SAM Publish_Final*, solicitation **70RSAT27R00000006**, due **20 Jan 2027, 1:00 p.m. ET**. Topic text is Appendix A pp. A-4–A-5. The DHS portal Registration and Submission Guide was not re-read in this update (sbir.dhs.gov previously returned 403). Confirm portal field labels before upload.

---

## 1. Executive summary

**DHS271-002**, *Bacterial Pathogen Origin Determination via Direct Methylome Sequencing*, is open. Submit only through the DHS SBIR Portal (https://sbir.dhs.gov/sbir/public). Deadline: **Wed 20 Jan 2027, 1:00 p.m. ET** (30 days from this update). Phase I is a firm-fixed-price contract: **$175,000 for a 5-month base**, plus an optional **$90,000 / 3-month** period, **$265,000** total, 5–8 months. Technical merit is ranked first and cost last. The Phase I technical proposal is capped at **15 pages**. Each small business may submit **no more than two proposals** in this solicitation.

Goliath can now write the proposal as a **feasibility study on an implemented research workflow**, with the origin classifier, stability filter, and field-sample limits as the Phase I questions. Do not write it as a finished origin product. There is still no validated laboratory-vs-environmental performance result.

The locked public panel is **one** laboratory MG1655 WT culture and **18** naturalized-isolate methylomes. A plain classifier on that panel learns **MG1655 versus SC strains**. That call is useless on an incoming sample of unknown strain. Phase I therefore deconvolves nuisance methylation first, then classifies the residual origin signal. Identifiability requires a matched panel in which origin, strain, and growth condition vary independently. Public data cannot supply that panel. Companion file: `DHS-technical-questions.md`. Send requirement questions by **29 Dec 2026**; the official cutoff is **30 Dec 2026, 1:00 p.m. ET**. **5 Jan 2027 is after that cutoff.**

Public technical questions are due **30 Dec 2026, 1:00 p.m. ET** to Danette Williams (`danette.williams@hq.dhs.gov`). Direct topic-POC contact closed 7 Dec 2026. Questions must clarify topic requirements. §3.8 rejects questions that seek advice on a solution approach.

---

## 2. What changed since the 8 Dec drafts

### Solicitation (pre-sol → final)

| Item | 8 Dec draft | Final solicitation (use this) |
|---|---|---|
| Document | Pre-solicitation `DHSSBIRFY27PRE` | Solicitation **70RSAT27R00000006**; SAM.gov search `DHSSBIRFY27` |
| Status | Opens 10 Dec | **Open** since 10 Dec 2026 |
| Public questions date | Pre-sol table printed “December 30, 2027” | **30 Dec 2026, 1:00 p.m. ET** (typo gone) |
| Topic TPOC | Timothy Stotish | **Danette Williams**, `danette.williams@hq.dhs.gov`. Phone for Stotish is no longer the listed contact |
| Questions after 7 Dec | Direct TPOC window | Technical questions only, to Danette Williams; no advice on solution approach [§3.8] |
| Proposal cap | 15 pages | Unchanged: **15 pages** Phase I technical PDF [§3.1] |
| Two-proposal limit | Not in the 8 Dec guide | **New in §3.0:** at most two proposals per SBC (and affiliates) in this solicitation |
| Phase I money | $175k–$265k, 5–8 months | Same band. Base **$175,000 / 5 months**; option **$90,000 / 3 months** [§3.5] |
| Topic DHS271-002 text | Pre-sol App. A | Phase I / II / III wording matches the pre-sol. References now include URLs |
| Certifications / foreign disclosure | SBA registry + foreign disclosure | Still required. Also cites Small Business Innovation and Economic Security Act of 2026 (P.L. 119-83) [§2.2, §2.4] |

Unchanged and still binding: NAICS 541715; PI primary employment with Goliath; U.S. performance; ≥ two-thirds of Phase I work by contract value at Goliath; no animal or human-subject testing in Phase I; TABA up to $6,500 on top of the Phase I band; 180-day proposal validity; monthly reports and a final comprehensive report.

### Platform (8 Dec → 21 Dec)

| 8 Dec draft said | 21 Dec status |
|---|---|
| Pipeline “not yet implemented”; no `microbial_gdna` on `main` | `bacterial_isolate` / `bacterial_ont_linear_motif` ships. `SamplePrepNanoporePipeline` and `BacterialMethylomeStudyLifecycle` are in tree |
| Motif / phasevarion step was “intended implementation; confirm by Jan” | `MojoMotifProfile` and `pipeline.bacterial_motif_compare` exist, including cross-strain motif-sequence join and phasevarion flags |
| Licensing was a risk to confirm | MIT GoliathAlign + GoliathExtractor `--mod-bam`. Dorado/modkit are not bundled |
| Write as planned platform | Write as **implemented research workflow + Phase I feasibility science** |
| Classifier / calibrated confidence / stability filter | Still Phase I work. Motif compare’s balanced-accuracy field is not an origin result |

---

## 3. Exact solicitation citations

| Item | Value | Source |
|---|---|---|
| Solicitation | 70RSAT27R00000006, FY 27.1 SBIR | Cover |
| Topic | **DHS271-002**; CBRN Defense; Appendix A A-4–A-5 | §7.0, App. A |
| Submission | https://sbir.dhs.gov/sbir/public only | §3.1, §6.0 |
| Deadline | 20 Jan 2027, 1:00 p.m. ET; late proposals not accepted | §6.0 |
| Technical questions | Due 30 Dec 2026, 1:00 p.m. ET, `danette.williams@hq.dhs.gov` | §3.8, App. A |
| Q&A posted | 6 Jan 2027 on SAM.gov and the DHS SBIR site | §1.4, §3.8 |
| Award notice | Within 90 calendar days of close | §4.2 |
| Phase I start | ~ early May 2027 | §1.4 |
| DHS news | https://www.dhs.gov/science-and-technology/news/2026/12/11/dhs-opens-solicitation-small-businesses-accelerate-breakthrough-homeland-security-technologies | 11 Dec 2026 |

### Dates (ET)

| Event | Date |
|---|---|
| Solicitation open | 10 Dec 2026 |
| Public technical questions due | **30 Dec 2026, 1:00 p.m. ET** |
| Q&A posted | 6 Jan 2027 |
| **Proposal deadline** | **20 Jan 2027, 1:00 p.m. ET** |
| Phase I begins | ~ early May 2027 |
| Phase II proposals due | ~ Oct 2027 |

---

## 4. How to present the proposal

### 4.1 What DHS wants (use their words)

From DHS271-002, final Appendix A:

- **Objective:** “Develop a documented workflow that culminates with the capability to discern, for a given bacterial species, whether it was environmentally acquired versus laboratory propagated.”
- **Problem:** methylation “is dynamic, can change with growth conditions and environment, and may not be stable enough to serve as a single, universal signature”; the solution “must also work on low-input, mixed, degraded, and field-relevant samples while producing defensible, repeatable results”; “limited reference data” and “no established, operational workflow.”
- **End capability:** “quantitative confidence measures of methylation-based pathogen origin (i.e., environmental, laboratory-grown, or engineered)” plus “reference data and analytic workflows.”
- **Phase I:** “Determine the feasibility of using nanopore sequencing to detect pathogen DNA methylation patterns that help distinguish environmental from laboratory growth conditions. The Phase I outcome is a proof-of-concept workflow and small dataset demonstrating a usable discrimination signal with basic performance metrics.”
- **Phase II:** multiple pathogens and sample types, refined feature extraction and classification, a reference database, and an automated or semi-automated pipeline.

Phase I wording is **environmental vs laboratory growth conditions**. The Objective is **environmentally acquired vs laboratory propagated**. Engineered appears in the end-state capability. Keep engineered as a labeled stretch using transparent proxies. Ask DHS, before 30 Dec 2026, whether Phase I requires origin-class discrimination, growth-condition discrimination, or both, and whether an incoming isolate may arrive without strain metadata.

### 4.2 Evaluation criteria (Phase I, decreasing importance) [§4.1]

1. Technical Merit
2. Staff Qualifications and Capability
3. Potential for Commercialization
4. Cost/Price

Only submitted proposal text is evaluated [§3.1].

### 4.3 Required Technical Proposal sections, in order [§3.4]

I. Identification and Significance of the Problem or Opportunity  
II. Phase I Technical Objectives  
III. Phase I Work Plan  
IV. Related R/R&D  
V. Key Personnel and Bibliography of Directly Related Work  
VI. Relationship with Future R/R&D  
VII. Commercialization Strategy  
VIII. Facilities/Equipment  
IX. Subcontractors/Consultants  
X. Potential Post Applications  
XI. Prior, Current, or Pending Support of Similar Proposals or Awards  

Suggested page budget for the **15-page total** (suggestion, not a DHS rule):

| Section | Pages |
|---|---|
| I Significance | 1.5 |
| II Objectives | 1.0 |
| **III Work Plan** | **5.5** |
| IV Related R/R&D | 1.5 |
| V Key Personnel (resumes count) | 2.0 |
| VI Future R/R&D | 0.75 |
| VII Commercialization | 1.5 |
| VIII Facilities | 0.5 |
| IX Subs/consultants | 0.25 |
| X Post applications | 0.25 |
| XI Prior support | 0.25 |

Format: single column, 12-pt Times New Roman, 1" margins, letter paper; 10-pt allowed in tables/figures. Header on every page: company name, topic number, proposal number. One unlocked PDF.

### 4.4 Recommended narrative

**Lead sentence for Section I** (revise after the 6 Jan 2027 Q&A if DHS narrows Phase I to growth conditions only):

*"Goliath will test whether nanopore-native bacterial methylomes can be deconvolved into strain, growth-condition, chemistry, and origin components, and whether the residual origin signal can support a calibrated call, including abstention, for an incoming sample of unknown strain."*

**A. Problem → Section I.** Natural occurrence vs laboratory manipulation. Current attribution uses SNPs, gene content, phylogeny, culture, and PCR. Methylation is promising and dynamic. A plain classifier trained on MG1655 versus the SC isolates learns strain identity. Innovation: treat observed methylation as strain effect + condition effect + chemistry effect + origin effect; estimate the nuisance terms from the sample itself; classify only the residual. Cite topic references [1–5] (now with URLs in the final Appendix A).

**B. Technical approach → Sections II and III.** The workflow that already runs is the starting point. Phase I adds the origin science.

1. Native DNA, ligation nanopore library, no PCR or bisulfite.
2. Ingest `MM`/`ML`-tagged uBAM or linear modBAM. Default path skips bundled basecalling.
3. `MojoLongReadAlign` (preserve `MM`/`ML`) → Nanopore align QC → `GoliathExtractor --mod-bam` for strand-preserved `m6A` / `m4C` / `5mC` → `MojoMotifProfile`.
4. Motif layer: known *E. coli* Dam / Dcm / EcoKI table plus discovered IUPAC motifs; cohort RM gain/loss and phasevarion flags via `bacterial_motif_compare`. Prefer rarer RM motifs and phasevarion switches over Dam/Dcm alone.
5. **Phase I deconvolution (to be built and tested):** for each incoming sample, estimate nuisance methylation from the sample itself: which motifs exist in its genome, global occupancy, motif-class ratios, coverage, and chemistry. Subtract those components. The sample carries its own controls, so origin scoring does not require strain or condition metadata.
6. **Phase I residual classifier (to be built and tested):** classify only the residual origin signal. Report quantitative confidence. If the residual collapses under strain or condition holdout, emit **indeterminate** rather than a guessed origin.
7. **Identifiability & chemistry-bridge constraint, write this into the Work Plan:** deconvolution separates origin from strain and condition only if the training panel varies those factors independently. Committed base: sequence MG1655, BW25113, and W3110 × 6 G3 conditions on R10.4.1, and keep public SC419/SC452/SC469 methylomes as the natural panel. That varies origin and strain independently. Chemistry stays a nuisance term unless the SC strains can be resequenced on R10.4.1. To calibrate the R9.4.1→R10.4.1 axis, pair per-chemistry WGA zero-floor and conserved Dam/Dcm active-ceiling anchors with a matched-strain MG1655 R9/R10 bridge (`DHS-chemistry-R9-vs-R10.md`). Supporting precedent: Shi et al. (*Serican J. Med.* 2025;2(2), `doi:10.17161/sjm.v2i2.23664`, `PMID: 41658019`, `PMCID: PMC12880221`) showed in 6 paired human RCC samples that R9→R10 shifts are systematic middle-compression (R9 overestimates hypomethylated promoters and underestimates hypermethylated intronic/intergenic regions) largely corrected by `limma`. *Scope caveat:* Shi et al. measured human 5mC, whereas bacterial methylomes here are dominated by 6mA—cite strictly as precedent for correctability, not as a direct bacterial performance claim. Public data alone are 1 laboratory culture versus 3 naturalized strains. On that public panel, origin and strain are the same axis.
8. Evaluation: leave-one-strain-out and leave-one-condition-out on the matched panel; synthetic mixtures as a no-new-biology check that the residual survives mixing. Report confidence intervals and abstention rate.

Public data remain useful for workflow bring-up, for estimating condition effects on the three naturalized strains, and for showing that a plain classifier tracks strain. They are not the origin-training panel.

GoliathOmics already has human M-value residualization and cell-type deconvolution. The bacterial pack omits blood deconvolution. Bacterial origin deconvolution is Phase I work.

Pre-declare success criteria. **David, or a scientific advisor, must set the thresholds.** Form: “AUROC ≥ X, calibration error ≤ Y, abstention when strain-holdout residual is weak, with N biological replicates and confidence intervals.”

**C. Phase I work plan → Section III (5-month base).**

| Task | Months (from ~May 2027) | Content | Milestone / deliverable |
|---|---|---|---|
| T0 Kickoff | M1 | Kickoff call; 2-day Washington, DC post-award meeting (virtual if needed) [§3.5]; lock design, SOPs, success criteria | Monthly report #1; locked design |
| T1 Panel + workflow bring-up | M1–M2 | Confirm public accessions; provision *E. coli* K-12 MG1655 reference already scripted in GoliathOmics; run `SamplePrepNanoporePipeline` on the locked public panel; show that a plain classifier tracks strain | Sample manifest; QC reports; motif tables; strain-confounding check |
| T2 Sequencing | M2–M3 | Native-DNA ligation sequencing, no PCR. Committed: MG1655, BW25113, W3110 × 6 G3 conditions, R10.4.1. Contingent: resequence SC419/SC452/SC469 on R10.4.1 if MTA access is confirmed | Raw data with MM/ML tags; 18-sample manifest, or 36-sample manifest if SC access is confirmed |
| T3 Features + deconvolution | M2–M4 | Strand-resolved calls; RM motif and phasevarion features; estimate strain, condition, chemistry, and coverage from each sample; residualize | Feature table; nuisance estimates; residual profiles |
| T4 Residual classifier + confidence | M3–M5 | Classify residual origin signal; held-out strains and conditions; calibration; indeterminate rule when residual is weak | Metrics report, including abstention |
| T5 Stress tests | M3–M5 | Low-input titration, fragmentation, synthetic mixed-sample spike-in | Performance-vs-input/mix curves |
| T6 Final report | M5 | Documented workflow + small dataset + metrics; Phase II plan | Final comprehensive report |
| Monthly | M1–M5 | Monthly call and report [§5.2] | Reports 1–5 |

A 5-month Phase I ends about early October, before the ~October Phase II due date. If you take the 8-month option, still plan decisive results by month 4.

**D. Related R/R&D → Section IV.**

Existing Goliath work you can describe, with client/contact/date filled by David:

- GoliathOmics bacterial Nanopore methylome pack: `SamplePrepNanoporePipeline`, strand-preserved `m6A`/`m4C`/`5mC`, `MojoMotifProfile`, `bacterial_motif_compare`.
- GoliathAlign `MojoLongReadAlign` / `MojoMotifProfile` (MIT; CPU / NVIDIA / AMD tested).
- GoliathExtractor `--mod-bam` (MIT, HTSlib).
- GoliathOmics study lifecycle and database-governed execution.

State clearly that these are research tools. Origin discrimination is the proposed Phase I experiment. The NIH SBIR is a different effort; disclose only if aims overlap (Section XI).

Contrast with SNP/phylogeny/gene-content attribution, culture, PCR, and strain typing. Topic references: Tourancheau 2021; Galeone 2025; Feng 2025; Fu 2025; Shi 2025. If you also cite nanodisco, MicrobeMod, NanoMotif, or REBASE, verify each citation first.

**E. Key personnel / facilities → Sections V, VIII, IX (David fills).** PI primarily employed by Goliath. List foreign nationals (including permanent residents) with Form 11055. Wet-lab path is still the likely weak point: where cultures are grown, who sequences, U.S. core if needed. Goliath must perform at least two-thirds of Phase I work by contract value.

**F. Future R&D → Section VI.** Phase I proves that origin residual survives deconvolution on a matched panel, with calibrated abstention, and delivers a documented workflow. Phase II adds pathogens, sample types, a reference database of nuisance and origin components, and a semi-automated pipeline. Species-configurable references already exist; that is the Phase II scaling path.

**G. Commercialization → Section VII.** Answer all three items [§3.4]: (1) transition path to a named DHS use (biosurveillance, forensic, biodefense, border/customs) and private labs; (2) existing related technologies, why this workflow is better, and how you learned that; (3) current commercialization capability, or an honest “none” plus how you will add it. No invented customers or letters.

**H. Risks**

| Risk | Mitigation |
|---|---|
| Methylation changes with growth conditions | Estimate condition effect from the sample and the matched panel; hold out conditions; abstain if residual collapses |
| Origin confounded with strain | Do not train a plain MG1655-versus-SC classifier. Deconvolve strain motif repertoire first. Identifiability requires origin and strain to vary independently |
| Public panel cannot identify origin | State the limit. Use public data for bring-up and condition estimates. Sequence the 18-sample K-12 panel so origin and strain vary independently |
| SC strains not catalog items | 36-sample resequencing is contingent on MTA. Committed base is the 18-sample K-12 route. Confirm SC biosafety with the source lab |
| R9.4.1 vs. R10.4.1 chemistry confounding | Anchor each chemistry with WGA zero-floor and conserved Dam/Dcm active-ceiling controls plus a paired MG1655 R9/R10 bridge (`DHS-chemistry-R9-vs-R10.md`). Cite Shi et al. (2025, `PMID: 41658019`) strictly as human-5mC precedent that R9→R10 middle-compression is systematic and correctable (not a bacterial 6mA claim). Abstain when chemistry and origin remain unseparated; 36-sample R10.4.1 resequencing removes the axis if MTA is confirmed |
| Residual fails on held-out strain | Calibrated abstention is a deliverable. Low confidence is the correct output |
| Low-input / degraded / mixed samples | T5 titrations with reported limits of use |
| Public-data labels | Confirm isolation source on the host record; clinical isolates stay labeled clinical |
| Overclaiming | Phase I promises feasibility metrics on an implemented research workflow |
| Docs lag | Do not paste the architecture plan’s “not yet implemented” banner into the proposal |

### 4.5 Data and sample strategy

Companion file: `DHS-phase1-sample-panel.md`. Confirm every accession on its host before committing. Do not add unverified accessions.

- **Public lock, bring-up only:** one laboratory MG1655 WT methylome and 18 naturalized-isolate samples. Use it to run the existing workflow and to show strain confounding. Do not train origin on this lock.
- **Committed Phase I training panel:** matched 18-vs-18 design. Laboratory: 3 K-12 strains × 6 G3 conditions. Natural: SC419, SC452, SC469 × the same 6 conditions. Prefer one chemistry. Public archives do not supply the laboratory half.
- **Stretch:** engineered, only as labeled proxies (MTase knockout vs WT, Dam+/Dcm+ cloning hosts, inducible-Dam). Real engineered threat agents are Phase II/III.

Analysis path: native ONT → existing `SamplePrepNanoporePipeline` → motif/phasevarion features → Phase I deconvolution of strain, condition, chemistry, and coverage → residual origin classifier with calibrated abstention.

---

## 5. Volume-by-volume checklist (Phase I) [§3.1–§3.5]

Missing sections or over-limit PDFs are non-responsive.

| Item | Type | Limit |
|---|---|---|
| Cover Sheet | Portal | system. Technical Abstract ≤ **250 words** (public if awarded). Project Aims ≤ **500**. Summary of Results ≤ **500** |
| Briefing Chart | Portal | system, plus JPEG/PNG ≤ 1 MB, ~1.65:1. No proprietary content |
| Project Plan | Portal | system |
| Cost Proposal | Portal | system |
| Form 11055 | Portal | if foreign nationals |
| Disclosure of Foreign Affiliations | Portal | required |
| **Technical Proposal** | PDF | **15 pages** |
| SBA Company Registration | PDF | **1 page**, updated within 6 months |

Also: two-proposal solicitation cap [§3.0]; proprietary legend on the title page if used; asterisks in both margins; do not mark the whole proposal proprietary [§5.4]; no classified content; no animal or human-subject testing in Phase I [§5.14]; identify export-control issues [§5.15]. If summarizing the chemistry bridge on the 1-page Briefing Chart, note the human-5mC vs. bacterial-6mA scope boundary alongside any citation to Shi et al. (2025) (precedent for correctability, not a bacterial performance claim).

---

## 6. Registration and eligibility

1. SAM.gov → UEI and CAGE.
2. SBA Company Registry → SBC Control ID; upload the 1-page registration.
3. DHS SBIR Portal account.
4. SBIR.gov data-collection login.
5. Foreign-affiliation disclosure by the closing date.
6. Fraud, waste, and abuse training video: https://www.youtube.com/watch?v=VdqYEnZdIwk

Eligibility: SBC; NAICS 541715; not majority-owned by multiple VCs, hedge funds, or PE firms; PI primary employment with Goliath; U.S. performance.

---

## 7. Budget framing

Phase I base $175,000 / 5 months; option $90,000 / 3 months. Cost is ranked last and judged on reasonableness. Direct labor (name, category, hours, rate); overhead; ODCs; DC trip. Optional TABA ≤ $6,500 on top of the Phase I band, no fee or indirect on TABA [§5.11]. Subcontracts ≤ one-third of contract value.

Because the methylome workflow already exists, labor can shift from “build the extractor” toward panel curation, stability/classifier science, stress tests, and documentation. Do not budget as if the pipeline still has to be invented.

---

## 8. Section XI and the NIH SBIR

If the DHS proposal is identical or essentially equivalent to another submission or award, disclose it. Otherwise write exactly: **“No prior, current, or pending support for proposed work.”** Keep NIH aims distinct. A prior conversation recorded an NIH SBIR submission on 18 Dec 2026; confirm the actual status and whether any aim overlaps before filling Section XI.

---

## 9. Timeline from 21 Dec 2026

| By | Action |
|---|---|
| **21–23 Dec** | Confirm SAM / SBA / DHS portal / SBIR.gov. Decide PI, key personnel, foreign nationals, wet-lab path |
| 21–29 Dec | Draft Sections I–III from the updated outline. Confirm public accessions. Optional: run the existing pipeline on one public *E. coli* nanopore sample and use the real QC/motif output as Figure 1, with provenance |
| **29 Dec** | Send the §3.8 requirement questions in `DHS-technical-questions.md` to `danette.williams@hq.dhs.gov` |
| **30 Dec, 1:00 p.m. ET** | Official cutoff. Questions after this time will not be considered. **5 Jan is too late to ask** |
| 5 Jan | Prepare the Section II/III revision; do not send new technical questions |
| 6 Jan | Read Q&A; lock whether Phase I must call origin on an isolate of undeclared strain, and whether public data alone can be the Phase I dataset |
| 13 Jan | Red team; cost tie-out |
| **~15 Jan** | Upload. Leave buffer for portal traffic [§6.0]. Help Desk (571) 446-4869, `OIPPortalHelpDesk@hq.dhs.gov` |
| **20 Jan, 1:00 p.m. ET** | Deadline |

---

## 10. Facts David still must supply

**Company:** SAM/UEI/CAGE; SBA Control ID; portal accounts; ownership; NAICS/U.S. ownership; foreign affiliations; overhead; fee.  
**People:** PI and % time (and NIH SBIR time if both); resumes; foreign nationals; consultants.  
**Wet lab:** culture/extraction site; sequencer ownership; BSL; U.S. core/subcontractor.  
**Science:** matched-panel strains and sequencing site; success thresholds, including abstention; engineered stretch in or out; which public accessions survive host confirmation.  
**Commercialization:** any real DHS or end-user contact; IP; commercial track record or “none.”  
**Optional Figure 1:** only from a real pipeline run, with accession and date.

---

## 11. Sources

- DHS, *FY 27.1 SBIR Solicitation_SAM Publish_Final*, 70RSAT27R00000006, uploaded copy used for this update. Sections cited: §1.4, §1.5, §1.8, §2.1–§2.4, §3.0–§3.8, §4.1–§4.2, §5.1–§5.2, §5.4, §5.8, §5.11, §5.14–§5.15, §6.0, §7.0, Appendix A A-4–A-5.
- DHS news release, 11 Dec 2026 (solicitation open; same dates and award bands).
- GoliathOmics: `docs/usage/26-bacterial-nanopore-methylome-pack.md`, `docs/workflows/sample-prep.md`, `docs/operators/process-packs.md`, `bacterial_ont_linear_motif.procedure.json`, `sample_prep_nanopore.program.json`, `bacterial_methylome_study_lifecycle.program.json`, `packages/omicsfeatures/omics_features/bacterial_motif.py`, example pack under `docs/examples/samd/bacterial-nanopore-methylome/`. Human residualization exists (`pipeline.residualize_fit`); bacterial origin deconvolution does not.
- GoliathAlign: `README.md`, `docs/platforms.md`, `docs/cli.md`.
- GoliathExtractor: `README.md` (`--mod-bam`).
- Companion files in this folder: `DHS-capability-inventory.md`, `DHS-chemistry-R9-vs-R10.md`, `DHS-technical-volume-outline.md`, `DHS-phase1-sample-panel.md`, `DHS-technical-questions.md`, `cohorts/README.md`.
- Empirical R9→R10 batch-correction precedent (human 5mC only, not a direct bacterial 6mA performance claim): Shi X, Lu X, Chen X, Yu S, Arnold RS, Master VA, Zhao JC. *Impact of Nanopore Flow Cell Types on DNA Methylation Detection.* *Serican Journal of Medicine.* 2025;2(2). [`doi:10.17161/sjm.v2i2.23664`](https://doi.org/10.17161/sjm.v2i2.23664) · `PMID: 41658019` · `PMCID: PMC12880221`.
