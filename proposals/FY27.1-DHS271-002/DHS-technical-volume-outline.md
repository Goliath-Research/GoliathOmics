# DHS271-002 Phase I — Technical Proposal outline (paste into Word)

Updated **21 Dec 2026**. Format from final solicitation **70RSAT27R00000006 §3.4**: 12-pt Times New Roman, single column, 1" margins, letter paper; 10-pt allowed in tables/figures. **Header on every page: Goliath Research Inc. | DHS271-002 | Proposal No. ____.** One PDF, **max 15 pages total** (resumes and figures count), unlocked. Title page carries the DHS proprietary legend (§5.4) if you mark anything; mark pages with `*` in both margins. Section order is fixed. Companion files: `DHS-proposal-presentation-guide.md`, `DHS-phase1-sample-panel.md`, `DHS-capability-inventory.md`, `DHS-technical-questions.md`. Revise Sections II and III after the **6 Jan 2027** Q&A. Technical questions close **30 Dec 2026, 1:00 p.m. ET**.

**Claim rule for every section:** describe the bacterial methylome workflow as implemented research software. Describe origin discrimination, stability filtering, calibrated confidence, and field-sample limits as Phase I experiments. Do not paste performance numbers that have not been measured on real isolates.

---

**Title page** — Company, topic DHS271-002, title ("Bacterial Pathogen Origin Determination via Direct Methylome Sequencing: …"), PI, proposal number, proprietary legend (if used).

## I. Identification and Significance of the Problem or Opportunity (≈1.5 p)

Paste-ready opening (edit names/thresholds only):

> Goliath will test whether nanopore-native bacterial methylomes can be deconvolved into strain, growth-condition, chemistry, and origin components, and whether the residual origin signal can support a calibrated call, including abstention, for an incoming sample of unknown strain.

Then: the DHS decision (natural occurrence vs laboratory manipulation); why PCR / WGS / SNP attribution leaves a gap; why methylation is promising and dynamic; what is new versus topic references 1–5.

What is new, stated accurately:

- An implemented MIT workflow already extracts strand-preserved `m6A` / `m4C` / `5mC`, profiles RM motifs, and compares cohorts by motif sequence, including phasevarion flags.
- Phase I adds the missing origin science: deconvolution of strain, condition, chemistry, and coverage; residual origin classification; held-out-strain evaluation; calibrated abstention; and limits on low-input / degraded / mixed samples.
- A plain classifier on the public panel would learn MG1655 versus SC strains. That call does not transfer to an incoming isolate of unknown strain.

Do not claim a validated origin classifier or an operational three-class system.

## II. Phase I Technical Objectives (≈1 p)

Committed scope: **deconvolve nuisance methylation, then classify residual origin** on a matched *E. coli* panel. Observed methylation is modeled as strain effect + condition effect + chemistry effect + origin effect. Nuisance terms are estimated from the incoming sample itself: motif repertoire, global occupancy, motif-class ratios, coverage, and chemistry. Engineered is a labeled stretch using proxies (MTase-knockout vs WT, Dam+/Dcm+ cloning hosts, inducible-Dam), not real synthetic pathogens.

**Identifiability, state this in the proposal:** deconvolution separates origin from strain and condition only if training varies those factors independently. The committed 18-sample route sequences MG1655, BW25113, and W3110 × 6 G3 conditions and keeps public SC419/SC452/SC469 methylomes as the natural panel. That varies origin and strain independently. Chemistry remains collinear with origin unless the 36-sample R10.4.1 resequencing of the SC strains is available. Public data alone are 1 laboratory culture versus 3 naturalized strains. On that public panel, origin and strain are the same axis.

**Validation without treating public data as origin truth:** synthetic mixtures and held-out strains/conditions test whether residual origin signal survives. If residual collapses under strain holdout, the model reports low confidence. Calibrated abstention is part of the deliverable.

Objectives as technical questions (David sets the numeric pass criteria):

1. After deconvolution, does residual methylation separate laboratory-propagated from naturalized *E. coli* on held-out strains and conditions?
2. Can nuisance components be estimated from a single incoming sample with no strain or condition metadata?
3. Does the residual survive synthetic mixtures, or does the model abstain?
4. How does the residual degrade with low input, fragmentation, and mixing?

Pass-criteria form: AUROC ≥ X, calibration error ≤ Y, abstention rate reported, on held-out strains and conditions, with confidence intervals.

## III. Phase I Work Plan (≈5.5 p) — the largest section

Describe **how, when, and where**. For each task: purpose, method, who, estimated hours per key person, milestone, deliverable. Include a Gantt table (months 1–5, option to 8), monthly call/report cadence, Washington DC post-award meeting, final comprehensive report, and a risk table (dynamic methylation is risk #1). Final deliverables: documented proof-of-concept workflow + small dataset + metrics.

### Implemented workflow to name in the methods

Default Phase I analysis path, already present in GoliathOmics procedure `bacterial_ont_linear_motif`:

1. Ingest native Nanopore `MM`/`ML`-tagged uBAM or FASTQ (`skipBasecall=true`). Pre-aligned linear modBAM is accepted after `validate_mod_bam`.
2. `MojoLongReadAlign` against a species-configurable reference (default recipe: *E. coli* K-12 MG1655 `NC_000913.3`), preserving modification tags.
3. Nanopore alignment QC gate.
4. `GoliathExtractor --mod-bam` → strand-preserved `{contig}-m6A.h5`, `{contig}-m4C.h5`, `{contig}-5mC.h5`.
5. Extraction QC gate.
6. `MojoMotifProfile` → `{sample_id}.motifs.h5` (known Dam `GATC`, Dcm `CCWGG`, EcoKI motifs, plus discovery).
7. Study lifecycle: locus-level centroid / detector / mapper / enricher, plus `pipeline.bacterial_motif_compare` for RM gain/loss and phasevarion flags. Cross-strain joins use motif sequence, so coordinates need not match.

Phase I science built on that path: estimate strain, condition, chemistry, and coverage from each sample; subtract those components; classify residual origin; calibrate; abstain when residual is weak; hold out strains and conditions; test synthetic mixtures. Human M-value residualization (`pipeline.residualize_fit`) exists for other assays. Bacterial origin deconvolution is Phase I work. The bacterial pack omits blood cell deconvolution.

Licensing sentence: GoliathAlign and GoliathExtractor are MIT-licensed. The workflow does not bundle Dorado, modkit, or ONT Public License v1.0 models. If raw POD5 is used, basecalling is an operator-supplied licensed tool.

Hardware sentence: GoliathAlign long-read and motif engines run through Mojo `DeviceContext`. Direct hardware testing to date covers CPU, NVIDIA, and AMD.

Format & chemistry convergence sentence: Newly sequenced R10.4.1 isolates delivered as native POD5 (or live-called `MM`/`ML`-tagged uBAM) and legacy R9.4.1 public natural-isolate FAST5 archives enter the same `GoliathOmics` path via a pluggable, chemistry-matched basecalling/format-normalization step (converting R9.4.1 FAST5 to POD5 via `pod5 convert fast5` where required, with no conversion for native R10.4.1 POD5) that emits standardized `MM`/`ML`-tagged uBAM. From uBAM onward, both cohorts traverse the identical portable pipeline—`GoliathAlign` (`MojoLongReadAlign` in Mojo on AMD ROCm, NVIDIA, or CPU) → `GoliathExtractor --mod-bam` (Zstd HDF5) → `MojoMotifProfile` → `bacterial_motif_compare` (joined on canonical motif identity across strain assemblies), with sequencing chemistry explicitly modeled as a covariate.

Chemistry-bridge precedent sentence (paste-ready): Recent paired evidence indicates that R9→R10 methylation shifts are systematic and correctable rather than arbitrary noise: in 6 human RCC samples sequenced on both chemistries, R9 systematically overestimated 5mC at hypomethylated promoters and underestimated 5mC at hypermethylated intronic/intergenic regions, and batch correction (`limma`) largely removed the shift to restore paired-sample clustering (Shi et al., *Serican J. Med.* 2025;2(2), `doi:10.17161/sjm.v2i2.23664`, `PMID: 41658019`, `PMCID: PMC12880221`). This motivates our paired-strain MG1655 R9/R10 bridge plus within-sample WGA zero-floor and conserved Dam/Dcm active-ceiling anchors; because Shi et al. measured human 5mC while our bacterial signal is dominated by 6mA (with secondary 5mC/4mC), it is cited solely as precedent for correctability, not as a direct bacterial performance claim.

### Sample-panel prompt

Public lock, bring-up only: `cohorts/README.md`. Lab: one *E. coli* K-12 MG1655 WT laboratory culture (AWS POD5 `Ecoli_WT_5kHz`; SRA provenance `SRR30993121` / `PRJNA1172918`). Natural: 18 native G3 samples from SC419/SC452/SC469 (FAST5 `PRJEB57097`). Use this lock to run the workflow and to show that a plain classifier tracks strain. Do not train origin on it.

Committed training panel: sequence MG1655, BW25113, and W3110 under the same six G3 conditions on R10.4.1. Keep public SC419/SC452/SC469 R9.4.1 methylomes as the natural panel. Chemistry is a deconvolution nuisance term. Contingent 36-sample route: resequence the three SC strains on R10.4.1 only if MTA access is confirmed. Those SC strains have no catalog listing found on 21 Dec 2026. Invent no accessions. Do not pad the laboratory side with re-basecalls, WGA, DM/M.SssI, or clinical isolates. Confirm SC biosafety with the source lab; do not assume BSL-1.

Engineered stretch, labeled proxy: WT/DM pair and DM+M.SssI.

### Holdout prompt

Commit to **leave-whole-strain-out and leave-whole-condition-out** on both origin classes of the matched panel. Add synthetic mixtures. If residual origin signal collapses under strain holdout, report indeterminate. Report confidence intervals and abstention.

### Platform prompt

ONT-first for Phase I (public isolate breadth; native modification tags). PacBio as orthogonal ground truth for 6mA/4mC calling where available.

### Risk-language prompt

Fold in: dynamic methylation; strain confounding; identifiability requires a matched panel; chemistry mismatch on the public lock; motif presence over per-site level (Dam/Dcm are poor discriminators alone); caller-threshold / modFDR evaluation; whole-strain holdout with CIs; calibrated abstention when residual fails.

### Bring-up prompt (new)

Month 1 includes provisioning the existing *E. coli* K-12 reference (`scripts/download_ecoli_k12_mg1655.sh`) and a dry-run of `SamplePrepNanoporePipeline` on one confirmed public isolate. A Figure 1 is allowed only from that real run, with accession and date.

## IV. Related R/R&D (≈1.5 p)

Show the field (topic references 1–5, with the URLs now printed in final Appendix A). For Goliath related work give: short description, client and contact name/phone, completion date.

Related Goliath work to describe, without origin-performance claims:

- GoliathOmics bacterial Nanopore methylome pack (`bacterial_isolate`, `SamplePrepNanoporePipeline`, `BacterialMethylomeStudyLifecycle`).
- Strand-preserved `m6A`/`m4C`/`5mC` extraction and RM motif / phasevarion comparison.
- Species-configurable references.
- Database-governed execution on the GoliathOmics platform.

Say how Phase I differs: those tools produce methylome and motif features. Human residualization and cell-type deconvolution exist for other assays. Bacterial origin deconvolution has not been built or validated.

## V. Key Personnel and Bibliography of Directly Related Work (≈2 p)

PI first (primarily employed by Goliath), then key staff/consultants: role, relevant experience, 3–5 directly related publications or work products. List any foreign national (country of origin, visa/work-permit type, level of involvement); no Privacy Act data. Form 11055 is completed in the portal.

## VI. Relationship with Future R/R&D (≈0.75 p)

Phase I success = residual origin signal after deconvolution, documented workflow, matched small dataset, basic metrics, calibrated abstention. Phase II = multiple pathogens and sample types, refined deconvolution and classification, reference database of nuisance and origin components, automated/semi-automated pipeline. Species-configurable references are the scaling path. Phase III = biosurveillance, forensic, biodefense, and laboratory QA use named in the topic.

## VII. Commercialization Strategy (≈1.5 p)

Answer all three: (1) strategy and transition path to a specific DHS component / other agencies / private markets; (2) existing related technologies, why this is better, and how you learned that; (3) current ability to commercialize, or an honest "none" plus how you will add it. Real facts only.

Related technologies to discuss after you verify them: topic references 1–5; optionally nanodisco, MicrobeMod, NanoMotif, REBASE. Ascertainment method: literature and public tool licenses, not invented customer interviews.

## VIII. Facilities/Equipment (≈0.5 p)

Sequencers, extraction/culture lab, compute (CPU / NVIDIA / AMD as actually available); any equipment to be bought; U.S. performance; environmental/health compliance for emissions, effluent, waste, hazardous materials.

Compute sentence you can use: analysis runs on the GoliathOmics worker model; GoliathAlign long-read and motif steps have been hardware-tested on CPU, NVIDIA, and AMD.

## IX. Subcontractors/Consultants (≈0.25 p)

Who, what they do, cost; Goliath performs ≥ 2/3 of the work by contract value; U.S. only unless justified; separate any TABA provider.

## X. Potential Post Applications (≈0.25 p)

(1) Commercial applications (biotech/pharma, clinical and environmental labs, biosafety/biosecurity services); (2) federal uses named in the topic (public health, biodefense, forensics, border/customs).

## XI. Prior, Current, or Pending Support of Similar Proposals or Awards (≈0.25 p)

If none: **"No prior, current, or pending support for proposed work."** If any (including NIH SBIR overlap), list: agency and address, date, title, PI, solicitation number/date, contract number, topic.

---

**Separate portal items (not in the 15 pages):** Cover Sheet (Technical Abstract ≤250 words — public if awarded; Project Aims ≤500 words with milestones per aim; Summary of Results ≤500 words); Briefing Chart (+ image ≤1 MB, ~1.65:1); Project Plan; Cost Proposal; Form 11055 (if foreign nationals); Foreign Affiliation Disclosure; SBA Company Registration PDF (1 page, ≤6 months old). **Deadline: Wed 20 Jan 2027, 1:00 p.m. ET.** Solicitation cap: two proposals per SBC.
