# DHS271-002 Phase I — Technical Proposal outline (paste into Word)

Updated **21 Dec 2026**. Format from final solicitation **70RSAT27R00000006 §3.4**: 12-pt Times New Roman, single column, 1" margins, letter paper; 10-pt allowed in tables/figures. **Header on every page: Goliath Research Inc. | DHS271-002 | Proposal No. ____.** One PDF, **max 15 pages total** (resumes and figures count), unlocked. Title page carries the DHS proprietary legend (§5.4) if you mark anything; mark pages with `*` in both margins. Section order is fixed. Companion files: `DHS-proposal-presentation-guide.md`, `DHS-phase1-sample-panel.md`, `DHS-capability-inventory.md`.

**Claim rule for every section:** describe the bacterial methylome workflow as implemented research software. Describe origin discrimination, stability filtering, calibrated confidence, and field-sample limits as Phase I experiments. Do not paste performance numbers that have not been measured on real isolates.

---

**Title page** — Company, topic DHS271-002, title ("Bacterial Pathogen Origin Determination via Direct Methylome Sequencing: …"), PI, proposal number, proprietary legend (if used).

## I. Identification and Significance of the Problem or Opportunity (≈1.5 p)

Paste-ready opening (edit names/thresholds only):

> Goliath will test whether nanopore-native bacterial methylomes, summarized as restriction-modification (RM) motif methylation and phase-variable methyltransferase (phasevarion) states, contain growth-condition-invariant features that discriminate environmentally acquired from laboratory-propagated bacteria, and will report a calibrated confidence for each call.

Then: the DHS decision (natural occurrence vs laboratory manipulation); why PCR / WGS / SNP attribution leaves a gap; why methylation is promising and dynamic; what is new versus topic references 1–5.

What is new, stated accurately:

- An implemented MIT workflow already extracts strand-preserved `m6A` / `m4C` / `5mC`, profiles RM motifs, and compares cohorts by motif sequence, including phasevarion flags.
- Phase I adds the missing origin science: stability against growth-condition noise, held-out-strain evaluation, calibrated confidence, and limits on low-input / degraded / mixed samples.

Do not claim a validated origin classifier or an operational three-class system.

## II. Phase I Technical Objectives (≈1 p)

Committed scope: **two-class, laboratory-propagated vs environmental/natural *E. coli***. Engineered is a labeled stretch using proxies (MTase-knockout vs WT, Dam+/Dcm+ cloning hosts, inducible-Dam), not real synthetic pathogens.

Objectives as technical questions (David sets the numeric pass criteria):

1. Do motif-level methylation and phasevarion features separate laboratory-propagated from environmental/natural *E. coli* on held-out strains and conditions?
2. Which features stay stable across growth conditions? Prefer REBASE / RM motif presence and rarer RM or phasevarion systems over per-site Dam/Dcm fractions.
3. Can a classifier on the stable features output calibrated confidence and abstain as indeterminate?
4. How does the signal degrade with low input, fragmentation, and mixing?

Pass-criteria form: AUROC ≥ X, calibration error ≤ Y, on held-out conditions, N biological replicates, with confidence intervals.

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

Phase I science built on that path: origin-vs-condition stability scores; transparent classifier; calibration; indeterminate rule; held-out evaluation; stress tests.

Licensing sentence: GoliathAlign and GoliathExtractor are MIT-licensed. The workflow does not bundle Dorado, modkit, or ONT Public License v1.0 models. If raw POD5 is used, basecalling is an operator-supplied licensed tool.

Hardware sentence: GoliathAlign long-read and motif engines run through Mojo `DeviceContext`. Direct hardware testing to date covers CPU, NVIDIA, and AMD.

### Sample-panel prompt

Use the compact table in `DHS-phase1-sample-panel.md`. Lab: *E. coli* K-12 MG1655 WT/DM from the Nature benchmark (SRA PRJNA1172918 — confirm) + SquiDBase R10.4.1. Environmental/natural: G3 isolates SC419/SC452/SC469 under 5 conditions as the primary stability testbed (ArrayExpress E-MTAB-12128 / PMC9911048) + real SRA/ENA environmental accessions queried by `isolation_source`. Engineered stretch, labeled proxy: inducible-Dam (PMC166483), WT/DM pair, Dam+/Dcm+ hosts. Fill exact replicate counts. Invent no accessions.

### Holdout prompt

Commit to **leave-whole-strain-out and leave-whole-condition-out** splits. Report confidence intervals.

### Platform prompt

ONT-first for Phase I (public isolate breadth; native modification tags). PacBio as orthogonal ground truth for 6mA/4mC calling where available.

### Risk-language prompt

Fold in: dynamic methylation; condition clustering as a confounder; motif presence over per-site level (Dam/Dcm are poor discriminators alone); caller-threshold / modFDR evaluation; whole-strain holdout with CIs.

### Bring-up prompt (new)

Month 1 includes provisioning the existing *E. coli* K-12 reference (`scripts/download_ecoli_k12_mg1655.sh`) and a dry-run of `SamplePrepNanoporePipeline` on one confirmed public isolate. A Figure 1 is allowed only from that real run, with accession and date.

## IV. Related R/R&D (≈1.5 p)

Show the field (topic references 1–5, with the URLs now printed in final Appendix A). For Goliath related work give: short description, client and contact name/phone, completion date.

Related Goliath work to describe, without origin-performance claims:

- GoliathOmics bacterial Nanopore methylome pack (`bacterial_isolate`, `SamplePrepNanoporePipeline`, `BacterialMethylomeStudyLifecycle`).
- Strand-preserved `m6A`/`m4C`/`5mC` extraction and RM motif / phasevarion comparison.
- Species-configurable references.
- Database-governed execution on the GoliathOmics platform.

Say how Phase I differs: those tools produce methylome and motif features; they have not been validated as a pathogen-origin assay.

## V. Key Personnel and Bibliography of Directly Related Work (≈2 p)

PI first (primarily employed by Goliath), then key staff/consultants: role, relevant experience, 3–5 directly related publications or work products. List any foreign national (country of origin, visa/work-permit type, level of involvement); no Privacy Act data. Form 11055 is completed in the portal.

## VI. Relationship with Future R/R&D (≈0.75 p)

Phase I success = usable two-class discrimination signal, documented workflow, small dataset, basic metrics. Phase II = multiple pathogens and sample types, refined features/classifier, reference database, automated/semi-automated pipeline. Species-configurable references are the scaling path. Phase III = biosurveillance, forensic, biodefense, and laboratory QA use named in the topic.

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
