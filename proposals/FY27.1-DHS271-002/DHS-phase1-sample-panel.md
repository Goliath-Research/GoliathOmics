# DHS271-002 Phase I — Public-data sample panel (paste-ready for the Work Plan)

Updated **21 Dec 2026**. Compact, citation-backed. All data is **public**; no human subjects. The locked Phase I panel is in [`cohorts/`](cohorts/README.md). Accessions in those manifests were checked on ENA, NCBI BioSample, ArrayExpress, and AWS on 21 Dec 2026. **Do not add accessions that aren't verified on the source.** Requirement questions for DHS are in [`DHS-technical-questions.md`](DHS-technical-questions.md); send them by **29 Dec 2026**. The official cutoff is **30 Dec 2026, 1:00 p.m. ET**.

## Locked Phase I panel

| Role | Locked samples | Primary public ingest | Holdout |
|---|---|---|---|
| Laboratory bring-up | 1 biological unit: *E. coli* K-12 MG1655 WT laboratory culture | AWS POD5 `Raw/pod5/bacteria/Ecoli_WT_5kHz/Ecoli_WT_5kHz.pod5`; SRA provenance `SRR30993121` / BioProject `PRJNA1172918` | Workflow bring-up and strain-confounding check. Not an origin-training class |
| Natural public panel | 18 native samples: SC419, SC452, SC469 × 6 growth conditions | ENA FAST5 `PRJEB57097`; FASTQ backup `PRJEB55588` / ArrayExpress `E-MTAB-12128` | Condition-effect estimates. Hold out SC469 and 42°C when testing residual survival |

This public lock is **1 laboratory culture versus 18 natural samples**. The 18 natural samples are 3 strains × 6 conditions. A plain classifier on this lock learns MG1655 versus SC strains.

Label the environmental class as **naturalized isolates sequenced after laboratory culture**. Isolation sources from the assembly BioSamples: SC419 sediment, SC452 soil, SC469 water, St Louis River / Lake Superior, Minnesota. Public FASTQ from both cohorts lacked `MM`/`ML` tags, so Phase I ingest starts from POD5 or FAST5 plus an operator-supplied modification caller. Full manifests, WGA controls, stretch proxies, and exclusions: `cohorts/README.md`.

**Analysis path (updated):** confirmed public native-methylation runs are processed with the implemented GoliathOmics procedure `bacterial_ont_linear_motif` (`SamplePrepNanoporePipeline` → `GoliathExtractor --mod-bam` → `MojoMotifProfile` → `bacterial_motif_compare`). That path produces features. It does not by itself prove laboratory-vs-environmental discrimination.

## Deconvolution design

A plain classifier learns MG1655 versus SC strains. That is useless on an incoming sample of unknown strain.

Phase I model:

**observed methylation ≈ strain effect + condition effect + chemistry effect + origin effect**

Estimate nuisance components from the sample itself: which motifs exist in its genome, global occupancy, motif-class ratios, coverage, and chemistry. Subtract them. Classify only the residual origin signal. The sample carries its own controls, so scoring does not require strain or condition metadata.

## Two honest constraints for the proposal

1. **Identifiability.** Deconvolution separates origin from strain and condition only if the training panel varies them independently. The matched 18-vs-18 panel does that: 3 laboratory strains × 6 conditions versus 3 naturalized strains × 6 conditions. Public data cannot. On the public lock, origin and strain are the same axis, and no math separates them.
2. **Validation without treating public data as origin truth.** Synthetic mixtures and held-out strains/conditions test whether residual origin signal survives. If residual collapses under strain holdout, the model reports low confidence. Calibrated abstention is part of the deliverable.

## Where laboratory samples can come from

Keep the locked MG1655 WT POD5 for bring-up. Re-basecalls of that culture are not extra laboratory samples. WGA, DM, and M.SssI stay on the control/stretch list. Clinical isolates, including ATCC 25922, stay out of the laboratory class.

Public K-12 ONT runs that were checked and left unlocked were FASTQ-only, too shallow, antibiotic-evolved, amplicon/enzyme treatments, or obsolete chemistry. Tourancheau `PRJNA559199` / `SRR10032546` remains an optional later check; raw signal was not confirmed.

The laboratory half of the matched panel has to be sequenced: 3 laboratory K-12 strains, MG1655, BW25113, and W3110, under the same six G3 conditions, native DNA, R10.4.1. Those three strains are catalog items. SC419/SC452/SC469 have no ATCC/DSMZ/CGSC listing found on 21 Dec 2026. Strain-access details and unsent inquiries: `DHS-SC-strain-availability.md`.

## Two sequencing routes

| Route | What is sequenced | Strain access | Role in the proposal |
|---|---|---|---|
| **18-sample committed base** | MG1655, BW25113, W3110 × 6 G3 conditions, R10.4.1 | Catalog strains | Origin and strain vary independently. Public SC R9.4.1 methylomes remain the natural panel. Chemistry is a deconvolution nuisance term |
| **36-sample contingent route** | The 18 K-12 samples plus SC419/SC452/SC469 × 6 conditions on R10.4.1 | Requires MTA from Breckell/Silander or Sadowsky | Removes chemistry-origin collinearity. Cite only after a written access reply |

## The promise to make in the proposal

- **Committed Phase I:** deconvolve strain, condition, chemistry, and coverage; classify residual origin; report calibrated confidence and abstention. Sequence the 18-sample K-12 panel. Use public SC methylomes as the natural panel. PacBio remains orthogonal ground truth for base-modification calling where available.
- **Contingent 36-sample route:** resequence SC419/SC452/SC469 on R10.4.1 only if strain access is confirmed in writing before submission, or as a Phase I task contingent on MTA after award.
- **Public-lock limit:** state that origin and strain are not identifiable on the 1-versus-18 public panel.
- **Biosafety:** K-12 catalog strains are BSL-1 / risk group 1 on the ATCC/DSMZ records checked 21 Dec 2026. Confirm SC-strain classification with the source lab. Do not assume BSL-1.
- **Stretch (clearly labeled): engineered** represented by **transparent engineering proxies** — methyltransferase-knockout (DM) vs. wild-type pairs, Dam+/Dcm+ cloning hosts, and inducible-Dam perturbation — **labeled as engineering proxies.** Phase I does not claim detection of real engineered threat agents; that is Phase II/III scope.

Revise this promise after the 6 Jan 2027 Q&A if DHS narrows Phase I to growth-condition discrimination only.

## Sources by class

### Lab-grown / reference

| Source | Data | Use in proposal | Link status |
|---|---|---|---|
| Nature Communications nanopore benchmark (s41467-026-75183-6) | *E. coli* K-12 MG1655 WT **and** methyltransferase-knockout (DM); PacBio used as 6mA/4mC ground truth; raw POD5 on AWS `s3://ont-basemod-benchmark-data`; SRA **BioProject PRJNA1172918** | Core lab-class training data is **WT only**. DM / M.SssI are stretch proxies. PacBio GT validates the caller once the *E. coli* barcode is mapped | Verified 21 Dec 2026: BioSample `SAMN44284316` isolation source Laboratory culture; AWS POD5 `Ecoli_WT_5kHz.pod5`; SRA FASTQ lacks MM/ML |
| SquiDBase (NARGAB lqaf213) | Raw nanopore for microbes incl. legacy R9 and R10.4.1 *E. coli* | Extra lab-condition ONT data; use R10.4.1 for current chemistry | Publisher fetch blocked (HTTP 403, bot-block; not a 404) — open in browser to pull accessions |
| PacBio open-data *E. coli* SMRT runs (via the Nature paper) | Public SMRT reads | Orthogonal 6mA/4mC ground truth for calling validation | Cited via Nature; locate the exact runs on PacBio's data portal before citing |

Default GoliathOmics recipe for the lab-class reference: *E. coli* K-12 MG1655 `NC_000913.3` / `GCF_000005845.2`, known motifs Dam `GATC`, Dcm `CCWGG`, EcoKI bipartite. Provision with `scripts/download_ecoli_k12_mg1655.sh`.

### Environmental / natural

| Source | Data | Use in proposal | Link status |
|---|---|---|---|
| **G3 growth-condition study (jkac310; Breckell & Silander 2022)** | **3 naturalized *E. coli* isolates SC419, SC452, SC469**, ONT R9.4.1, each under 6 native conditions (M9 37°C ×2 reps, LB, 25°C, 42°C, 96 h stationary) | **Primary environmental class and stability testbed.** Same strains across conditions separate origin signal from growth-condition noise. DNA was sequenced after laboratory culture | Verified 21 Dec 2026: ArrayExpress **E-MTAB-12128**; FASTQ **PRJEB55588**; raw FAST5 **PRJEB57097**; assemblies `GCA_902810255.1` / `GCA_902810195.1` / `GCA_902810165.1` |
| Ottingham et al. benchmark (medRxiv 2025.07.24.25332173) | 199 isolates (*Klebsiella*, *Enterobacter*, *E. coli*), ONT R10.4.1 + Illumina; Figshare doi 10.26180/c.7942409.v1; SRA/ENA in Suppl. Table 1 | Breadth of isolates/species for generalization — **clinical biorepository.** If used, label it "clinical isolates" | medRxiv fetch blocked (HTTP 403, bot-block; not 404) — open in browser for Suppl. Table 1 |
| Megaplasmid methylation study (PMC12633466) | *E. coli* isolates from SRA; methylation links plasmids to hosts | Evidence that **plasmid-borne RM motifs** carry host/origin signal; supports motif-presence features. GoliathExtractor `--mod-bam` already extracts chromosome and plasmid contigs | Loads (HTTP 200) |
| SRA/ENA BioSample by `isolation_source` (water, soil, wildlife) + EnteroBase metadata | Public isolates with environmental provenance | Expand the true-environmental class; filter for ONT/PacBio native runs | Not yet queried — query and record accessions before committing |

### Engineered (stretch only; proxies)

| Source | Data | Use in proposal | Link status |
|---|---|---|---|
| NEB Dam/Dcm cloning-host notes | Dam+/Dcm+ cloning strains as a practical proxy | Engineering-proxy class; frame as lab-manipulated host background | NEB fetch blocked (HTTP 403, bot-block; not 404) |
| Inducible-Dam system (PMC166483) | Arabinose-inducible dam; methylation lost ~9 generations after induction stops | Controlled perturbation giving engineered-like, time-resolved labels | Loads (HTTP 200) |
| WT vs DM pair (Nature benchmark, above) | Methyltransferase knockout vs WT | Clean controlled perturbation for the engineered-proxy label | see Lab-grown row |
| SRA search: plasmid vectors / Keio knockout collection with native-methylation runs | Potential true engineered strains | Only if native-methylation ONT/PacBio runs actually exist — **unverified; do not cite until confirmed** | Not verified |

## Design cautions — write these into the Work Plan as methods and risks

1. **Methylation dynamics are real and strain/condition-dependent.** In the G3 data, 10-kb-window methylation fractions vary by methyltransferase, strain, and condition — in some windows <50% of motif sites are classified methylated (e.g., DCM in SC419 at 42°C near 100% while DAM in SC469 at 42°C mostly <50%). Treat per-site fraction as noisy. [G3 jkac310 / PMC9911048]
2. **Condition clustering is a confounder.** Replicates of the same condition correlate more strongly than cross-condition pairs (M9 replicates were each other's strongest correlate in almost all strains). Model growth state explicitly; stratify by it. [G3 jkac310]
3. **Prefer motif presence over per-site level.** Which methyltransferases a strain carries (REBASE motif content) is more stable than methylation fractions. **Dam and Dcm appear in all three natural isolates, so they are poor discriminators alone** — build features from **rarer RM-system motifs and phase-variable (phasevarion) systems.** The implemented `bacterial_motif_compare` step already flags RM gain/loss and phasevarion motifs; Phase I still has to show those flags track origin rather than growth condition. [G3 jkac310]
4. **Control FDR on base-modification calls (modFDR).** Make false-discovery control part of caller evaluation. GoliathExtractor `--mod-bam` exposes `--mod-threshold` (default 0.75) and `--canonical-threshold` (default 0.25); Phase I should report a modFDR protocol on the locked panel. [bioRxiv 10.1101/2024.11.19.624260]
5. **Hold out whole strains, not just samples,** to avoid leakage; with few strains per class, **report confidence intervals** and avoid single-point performance claims.
6. **Identifiability & chemistry-bridge precedent.** Origin residual is separable from strain and condition only on a panel that varies those factors independently. The public 1-versus-18 lock does not. For the R9.4.1→R10.4.1 chemistry axis, paired human RCC evidence shows R9 compresses 5mC toward the middle (overestimating hypomethylated promoters, underestimating hypermethylated intronic/intergenic regions) in a systematic, batch-correctable manner (Shi et al., *Serican J. Med.* 2025;2(2), `doi:10.17161/sjm.v2i2.23664`, `PMID: 41658019`, `PMCID: PMC12880221`), motivating our WGA-floor, Dam/Dcm-ceiling, and paired MG1655 bridge design ([`DHS-chemistry-R9-vs-R10.md`](DHS-chemistry-R9-vs-R10.md)). Cite strictly as precedent for correctability—Shi et al. measured human 5mC, whereas bacterial methylomes here are dominated by 6mA.
7. **Abstention.** If residual origin signal collapses under strain holdout, report low confidence. Do not guess.
8. **Platform:** ONT-first for Phase I, with **PacBio as orthogonal ground truth** for 6mA/4mC calling validation where available. [Nature s41467-026-75183-6]
9. **Feature extraction is no longer the unbuilt piece.** Sample-prep QC gates (alignment QC, extraction QC) already fail closed. Phase I reporting should include those QC outcomes per sample so a failed isolate is excluded rather than silently classified.

## What David must fill

The public bring-up panel is locked in `cohorts/`. Still open: sequencing site for the 18-sample K-12 panel; whether to send the SC-strain inquiries in `DHS-SC-strain-availability.md`; engineered stretch in or out; success thresholds, including abstention. Send the requirement questions in `DHS-technical-questions.md` by 29 Dec 2026. Optional: one real `SamplePrepNanoporePipeline` run on a confirmed public isolate, used only with its accession and date.
