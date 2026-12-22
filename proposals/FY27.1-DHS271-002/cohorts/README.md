# DHS271-002 Phase I cohorts

Locked **21 Dec 2026**. Public bacterial data only. No human subjects. Accessions below were checked on ENA, NCBI BioSample, ArrayExpress SDRF, G3 / Nature papers, and the AWS Open Data bucket `ont-basemod-benchmark-data`. Full sequencing files were **not** downloaded.

These files are the Phase I public bring-up panel: one laboratory MG1655 WT methylome and 18 naturalized-isolate samples. They do not train origin. A plain classifier on this lock learns MG1655 versus SC strains. Origin training requires a matched panel in which origin, strain, and condition vary independently. That laboratory half is not in this lock.

## Locked class sizes

| Cohort | Biological units | Sequencing samples in the labeled class | Chemistry |
|---|---|---|---|
| Laboratory-propagated | 1 MG1655 WT laboratory culture | 1 (`LAB_MG1655_WT_5kHz`) | R10.4.1, 5 kHz |
| Environmental/natural | 3 naturalized isolates (SC419, SC452, SC469) | 18 native samples (6 conditions × 3 strains) | R9.4.1 MinION |

The laboratory class is one biological culture. SRA runs such as `SRR30993121` / `SRR30993122` / `SRR30993124` are re-basecalls or sampling-rate processings of that culture. They are not extra lab replicates.

The environmental class is **naturalized isolates sequenced after laboratory culture** (M9 or LB; 25°C, 37°C, 42°C, or 96 h). The DNA was not extracted directly from sediment, soil, or water.

## Files

| File | Role |
|---|---|
| `laboratory_propagated.csv` | Locked lab cohort, one row |
| `environmental_natural.csv` | Locked environmental cohort, 18 native rows |
| `laboratory_propagated_ids.csv` / `environmental_natural_ids.csv` | Sample-ID lists for `phase1_project.json` |
| `phase1_project.json` | GoliathOmics-style two-cohort manifest and holdout split |
| `controls_and_stretch.csv` | WGA unmethylated controls and DM / M.SssI stretch proxies. Not labeled class members |
| `exclusions.csv` | Sources considered and left out of the locked classes |

## Laboratory-propagated cohort

Source: Nature Communications nanopore methylation benchmark (Kulkarni et al., s41467-026-75183-6), CSIR-CCMB. BioProject `PRJNA1172918`. BioSample `SAMN44284316`: *E. coli* K-12 MG1655, isolation source **Laboratory culture**, treatment WT, 5 kHz.

Primary ingest:

- `s3://ont-basemod-benchmark-data/Raw/pod5/bacteria/Ecoli_WT_5kHz/Ecoli_WT_5kHz.pod5` (5,514,902,120 bytes)

Canonical SRA provenance run: `SRR30993121` (`Ecoli_WT_kit14_5kHz_dorado_sup_v5`, 50,430 reads, 508,242,655 bases). Sequence backup only.

5mC ground truth on AWS: `Analysis/emseq_bam/bacteria/Ecoli/Ecoli_WT_rep01.deduplicated.bam` and `Ecoli_WT_rep02.deduplicated.bam`. PacBio 6mA/4mC ground truth is cited by the Nature paper at `https://downloads.pacbcloud.com/public/dataset/2021-11-Microbial-96plex/demultiplexed-reads/`; the *E. coli* barcode was not mapped in this lock.

Reference: `NC_000913.3` / `GCF_000005845.2`.

## Environmental/natural cohort

Source: Breckell & Silander, G3 2022, jkac310 / PMC9911048. ArrayExpress `E-MTAB-12128`. Basecalled FASTQ/BAM: ENA `PRJEB55588` / `ERP140502`. Raw FAST5: ENA `PRJEB57097` / `ERP142069`.

Strains, from G3 citing Ishii et al. 2006, with isolation metadata from the 2020 assembly BioSamples (`PRJEB36951`):

| Strain | Assembly BioSample | Assembly | Isolation source | Location |
|---|---|---|---|---|
| SC419 | `SAMEA6595218` | `GCA_902810255.1` | Sediment | St Louis River, Lake Superior, Minnesota, USA |
| SC452 | `SAMEA6595230` | `GCA_902810195.1` | Soil on the assembly BioSample; Upshore in Breckell & Silander 2020 Table 1 | same |
| SC469 | `SAMEA6595240` | `GCA_902810165.1` | Water | same |

Collected by Mike Sadowsky. Coordinates on the assembly records: 46°42'04"N, 92°12'26"W, Duluth, Minnesota watersheds.

Each strain has native FAST5 for M9 25°C, M9 37°C rep1, M9 37°C rep2, LB 37°C, M9 42°C, and M9 96 h. Primary ingest is the `PRJEB57097` FAST5 tarball. Matching `PRJEB55588` FASTQ runs are sequence backups.

G3 methods: MinION Mk1B, R9.4.1 flowcells, Guppy v4.2.2 basecalling, Nanodisco on FAST5. Public FASTQ/BAM are not Goliath-ready.

## Holdout split

Leave whole strain and whole condition out.

**Train**

- Lab: `LAB_MG1655_WT_5kHz`
- Environmental: SC419 and SC452 at 25°C, M9 37°C rep1, M9 37°C rep2, LB, and 96 h (10 samples)

**Locked test**

- Whole-condition holdout: SC419 42°C and SC452 42°C
- Whole-strain holdout: all six SC469 native samples

The laboratory side has no second strain, so origin and strain are the same axis on this public panel. Report that limit. Do not treat the 18 environmental condition samples as 18 independent strains. Do not train a residual origin classifier on this lock. Do not report two-class cross-validated balanced accuracy: `bacterial_motif_compare` returns no score when the smaller class has fewer than two samples. Use this lock for workflow bring-up, natural condition-effect estimates, and a strain-confounding check.

## Ingest path required before `bacterial_ont_linear_motif`

Default Goliath ingest needs `MM`/`ML`-tagged uBAM or modBAM (`skipBasecall=true`). Public FASTQ from both cohorts lacked those tags.

1. Lab: download WT 5 kHz POD5. Operator-supplied modification-aware basecaller writes one BAM with m6A, m4C, and 5mC. Then `SamplePrepNanoporePipeline`.
2. Environmental: download `PRJEB57097` FAST5. Convert or basecall with an operator-supplied R9.4.1-capable modification caller. Then the same pipeline, aligning each strain to its own assembly. Cross-strain comparison uses `bacterial_motif_compare` joined on motif sequence.

GoliathOmics does not bundle Dorado, modkit, or ONT models.

**Unified format & chemistry convergence:** Native R10.4.1 `POD5` requires no format conversion, whereas legacy R9.4.1 `FAST5` archives are normalized via `pod5 convert fast5` where required; both emit standardized `MM`/`ML`-tagged uBAM via a chemistry-matched, operator-supplied basecaller before entering the identical `GoliathAlign` (`MojoLongReadAlign`) → `GoliathExtractor --mod-bam` (Zstd HDF5) → `MojoMotifProfile` → `bacterial_motif_compare` path, with sequencing chemistry modeled as a covariate.

AWS `Analysis/modbam/bacteria/Ecoli/` files are split by mark. Example WT headers:

- `Ecoli_WT_5kHz_sup_v5r3_5mC.bam`: Dorado `dna_r10.4.1_e8.2_400bps_sup@v5.0.0` + `5mC_5hmC@v3`, aligned to `NC_000913.3`
- `Ecoli_WT_5kHz_sup_v5r3_6mA.bam`: same base model + `6mA@v3`

Those files are useful for caller checks. They are not the three-mark Phase I ingest BAMs.

## Design limits to write into the Work Plan

1. **Chemistry mismatch.** Lab is R10.4.1; environmental is R9.4.1. Deconvolution must estimate chemistry, and a matched R10 panel is the clean design. That resequencing is not in this public lock.
2. **Identifiability.** One MG1655 WT culture versus three naturalized strains. Origin and strain are the same axis. Residual origin classification needs the 18-sample K-12 panel so origin and strain vary independently. SC419/SC452/SC469 resequencing is contingent on MTA; no catalog listing was found on 21 Dec 2026. Confidence intervals and abstention are required. Re-basecalls, WGA, DM/M.SssI, and clinical isolates do not add laboratory replicates.
3. **Environmental label.** These are naturalized isolates grown in the laboratory before sequencing. Growth-condition methylation shifts are already documented in the G3 paper.
4. **Sample 3 SDRF conflict.** ArrayExpress Sample 3 (`ERR10114901`) lists cold stress 25°C, but the FASTQ filename is `SC419_37_native_rep2.fastq.gz` and the FAST5 title is `SC419_M9_rep2`. Sample 1 already covers SC419 25°C. The locked label follows the FAST5 title, filename, and the paper design of two M9 37°C replicates.
5. **Dam/Dcm are poor origin features alone.** G3 found Dam and Dcm in all three natural isolates. Prefer rarer RM motifs and phasevarion flags.
6. **WGA and DM stay off the labeled cohorts.** Use `controls_and_stretch.csv` for caller QC and labeled stretch only.

## What this lock does not include

No new environmental SRA accessions from an `isolation_source` query. No clinical isolates. No second laboratory culture. No engineered class in the committed panel. No downloaded POD5/FAST5 payloads. No measured AUROC.
