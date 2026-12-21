# DHS271-002 Phase I — Public-data sample panel (paste-ready for the Work Plan)

Updated **21 Dec 2026**. Compact, citation-backed. All data is **public**; no human subjects. Accessions below are **David's citations**, lightly checked on 8 Dec 2026 (see "Link status"); confirm each on the host before you commit to it in the proposal. **Do not add accessions that aren't verified on the source.**

**Analysis path (updated):** confirmed public native-methylation runs are processed with the implemented GoliathOmics procedure `bacterial_ont_linear_motif` (`SamplePrepNanoporePipeline` → `GoliathExtractor --mod-bam` → `MojoMotifProfile` → `bacterial_motif_compare`). That path produces features. It does not by itself prove laboratory-vs-environmental discrimination.

## The promise to make in the proposal

- **Committed Phase I (what you'll be graded on): two classes — laboratory-propagated vs. environmental/natural** *E. coli*, using public Oxford Nanopore (ONT) native-DNA data, with PacBio used as orthogonal ground truth for base-modification calling where available. This matches the topic's Phase I scope ("distinguish environmental from laboratory growth conditions").
- **Stretch (clearly labeled): engineered** represented by **transparent engineering proxies** — methyltransferase-knockout (DM) vs. wild-type pairs, Dam+/Dcm+ cloning hosts, and inducible-Dam perturbation — **labeled as engineering proxies.** Phase I does not claim detection of real engineered threat agents; that is Phase II/III scope.

## Sources by class

### Lab-grown / reference

| Source | Data | Use in proposal | Link status |
|---|---|---|---|
| Nature Communications nanopore benchmark (s41467-026-75183-6) | *E. coli* K-12 MG1655 WT **and** methyltransferase-knockout (DM); PacBio used as 6mA/4mC ground truth; raw POD5 on AWS Open Data (`ont_basemod_data`); modbam in NCBI SRA **BioProject PRJNA1172918** | Core lab-class training data; the WT/DM pair doubles as an engineered-proxy perturbation; PacBio GT validates the caller | Nature page loads (HTTP 200). PRJNA1172918 and the AWS bucket are David's citations — confirm on SRA/AWS before relying |
| SquiDBase (NARGAB lqaf213) | Raw nanopore for microbes incl. legacy R9 and R10.4.1 *E. coli* | Extra lab-condition ONT data; use R10.4.1 for current chemistry | Publisher fetch blocked (HTTP 403, bot-block; not a 404) — open in browser to pull accessions |
| PacBio open-data *E. coli* SMRT runs (via the Nature paper) | Public SMRT reads | Orthogonal 6mA/4mC ground truth for calling validation | Cited via Nature; locate the exact runs on PacBio's data portal before citing |

Default GoliathOmics recipe for the lab-class reference: *E. coli* K-12 MG1655 `NC_000913.3` / `GCF_000005845.2`, known motifs Dam `GATC`, Dcm `CCWGG`, EcoKI bipartite. Provision with `scripts/download_ecoli_k12_mg1655.sh`.

### Environmental / natural

| Source | Data | Use in proposal | Link status |
|---|---|---|---|
| **G3 growth-condition study (jkac310; Breckell & Silander 2022)** | **3 natural *E. coli* isolates SC419, SC452, SC469**, ONT, each under 5 conditions (M9 37°C ×2 reps, LB, 25°C, 42°C, 96 h stationary) | **Primary stability testbed** — same strains across conditions let you separate origin signal from growth-condition noise and test held-out conditions. Also the environmental class's training strains | Public G3 URL works; PMC mirror **PMC9911048**; data as **ArrayExpress E-MTAB-12128**; Nanodisco RDS on Figshare DOI 10.6084/m9.figshare.21569292. Use the public URLs. The institutional proxy link is not a public source |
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
6. **Platform:** ONT-first for Phase I, with **PacBio as orthogonal ground truth** for 6mA/4mC calling validation where available. [Nature s41467-026-75183-6]
7. **Feature extraction is no longer the unbuilt piece.** Sample-prep QC gates (alignment QC, extraction QC) already fail closed. Phase I reporting should include those QC outcomes per sample so a failed isolate is excluded rather than silently classified.

## What David must fill

Panel sizes and exact replicate counts per class; which SRA/ENA environmental accessions to include (after querying); whether the engineered-proxy class is in the committed scope or held as stretch; the held-out-strain/condition split; and the pre-declared success thresholds (AUROC, calibration error) with CIs. Optional: one real `SamplePrepNanoporePipeline` run on a confirmed public isolate, used only with its accession and date.
