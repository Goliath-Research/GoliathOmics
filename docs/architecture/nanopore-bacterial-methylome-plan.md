# Nanopore Bacterial Methylome (`m6A` / `m4C` / `5mC`) Domain Program Plan

> **Status:** Design & implementation plan (not yet implemented).  
> **Repository scope:** `GoliathOmics` + `GoliathAlign` (MIT, Mojo) + `GoliathExtractor` (MIT, C/`htslib`) — **zero `GoliathApp` platform changes required**.

---

## 1. Licensing, Commercial Use & GPU Portability Gate

Both `nanoporetech/dorado` and `nanoporetech/modkit` were evaluated and **excluded as core dependencies**:

| Evaluated tool | License & commercial restriction | NVIDIA / AMD GPU support | Decision |
| --- | --- | --- | --- |
| **`nanoporetech/modkit`** | **Oxford Nanopore Technologies PLC Public License v1.0** — not OSI open source; Section 1.10 restricts use to *"Research Purposes"* (*"not intended for or directed towards commercial advantages or monetary compensation"*). | Primarily **CPU-only Rust** (pileup & motif commands do not run on GPUs; only `open-chromatin predict` uses CUDA/Metal — **no AMD ROCm**). | **Replaced** by `GoliathExtractor --mod-bam` (`htslib` `MM`/`ML` extraction) + `GoliathAlign` `MojoMotifProfile` (GPU/CPU). |
| **`nanoporetech/dorado`** | Same **ONT Public License v1.0** (research-only restriction; even `Slorado` inherits ONT v1.0 for Dorado-derived components). | NVIDIA CUDA (`koi`) / Metal / CPU only — **no AMD ROCm**. | **Replaced** for alignment by `GoliathAlign` `MojoLongReadAlign` (NVIDIA + AMD + CPU); raw `POD5` basecalling exposed only as an **optional pluggable operator hook** (`skipBasecall: true` by default). |

### Three-Repository MIT-Licensed Architecture

1. **`GoliathAlign` (MIT, Mojo `DeviceContext`: NVIDIA CUDA + AMD HIP/ROCm + CPU):**
   - `MojoLongReadAlign`: non-bisulfite long-read linear aligner (`uBAM`/FASTQ -> coordinate-sorted, indexed linear `modBAM`, preserving `MM`/`ML` BAM tags; optional MIT-licensed `minimap2 -ax map-ont -y` CPU fallback).
   - `MojoMotifProfile`: GPU-accelerated (`nvidia` CUDA / `amd` HIP / `cpu`) bacterial IUPAC motif discovery (Type I bipartite, Type II, Type III RM motifs) and known-motif evaluation -> `motifs.h5` (`omics_features` layout) + `motifs_summary.json`.
2. **`GoliathExtractor` (MIT, C + `htslib` + HDF5/Zstd):**
   - Adds `--mod-bam` mode built on `htslib`'s MIT/BSD `bam_parse_basemod()` / `bam_next_basemod()` APIs to stream strand-preserved `MM`/`ML` modification calls (`A+a` -> `m6A`, `C+21839` -> `m4C`, `C+m` -> `5mC`) directly into canonical 1-based `methylation_data` HDF5 files (`{contig}-{m6A,m4C,5mC}.h5`) and `{sample_id}.extraction_manifest.json`.
3. **`GoliathOmics` (MIT, orchestration, DomainPrograms, analyte, procedure, QC, motif compare):**
   - Ingests `MM`/`ML`-tagged `uBAM` or pre-aligned linear `modBAM` by default (`skipBasecall: true`) matching on-device ONT MinKNOW outputs, while allowing an optional customer-configured `sample.nanopore_basecall` hook (`skipBasecall: false`) for raw `POD5` without bundling any ONT Public License v1.0 code or weights.

---

## 2. Goals & Confirmed Design Decisions

| Decision area | Confirmed choice |
| --- | --- |
| **Front-end input modes (v1)** | **Both** supported in v1: pre-basecalled `MM`/`ML`-tagged `uBAM` or linear `modBAM` (`skipBasecall: true`, default, commercially clean) **and** raw `POD5` via an optional pluggable operator hook (`sample.nanopore_basecall`, `skipBasecall: false`) -> `GoliathAlign` linear align (`skipAlign: false`). |
| **Modification contexts** | **All three**: `["m6A", "m4C", "5mC"]` (`MM`/`ML` ChEBI/mod codes `a` -> `m6A`, `21839` -> `m4C`, `m` -> `5mC`), strictly **strand-preserved** (never combine strands). |
| **Analyte (`cfg.analyte`)** | Canonical token **`bacterial_isolate`** (`molecular_class: "gDNA"`, matching the physical specimen-matrix rule in [Analyte profiles](../ANALYTE_PROFILES.md)), with **`microbial_gdna`** as first-class alias (plus `bacterial_gdna`, `bacteria`, `bacterial`, `microbial`, `prokaryote`, `bacterial_culture`). |
| **Reference & cross-species configurability** | Default committed site recipe for ***E. coli* K-12 MG1655** (`NC_000913.3` + `GCF_000005845.2` GFF3/GTF + `Dam`/`Dcm`/`EcoKI` motif TSV + STRING taxon `511145`). Genomes, plasmid contigs, GFF3/GTF annotations, known RM-motif TSVs, and STRING taxons are **site- and study-configurable** so operators can run or compare against any bacterial strain or species with zero hardcoded species in Python. |

---

## 3. Process-Pack Placement

`GoliathOmics` layers modality, analyte, procedure, and application study packs ([Process packs](../operators/process-packs.md)):

| Layer | Bacterial Nanopore artifact | Role |
| --- | --- | --- |
| **Process modality** (`regulatory.primary_modality`) | `methylation` | Reuses `MethylSample`, `pipeline.centroid`, `pipeline.detector`, `pipeline.mapper`, `pipeline.enricher`, `validation.*`, and CAAS without modifying workflow engine internals. |
| **Analyte** (`regulatory.primary_analyte` -> `cfg.analyte`) | `bacterial_isolate` (`workflow_engine/domain/analytes/bacterial_isolate.analyte.json`) | Turns off bisulfite conversion QC, disables `properly_paired` paired-end flagstat requirements, disables cfDNA fragmentomics, disables blood cell deconvolution, and lifts mammalian CHG/CHH caps. |
| **Assay procedure** (`pipelineProcedure` -> `cfg.assay_procedure`) | `bacterial_ont_linear_motif` (`workflow_engine/domain/profiles/procedures/bacterial_ont_linear_motif.procedure.json`) | Sets `libraryProtocol: "nanopore_native"`, `alignmentMode: "nanopore_linear"`, `contexts: ["m6A", "m4C", "5mC"]`, `useNanopore: true`, and points to the two new DomainPrograms below. |
| **SamplePrep DomainProgram** | `SamplePrepNanoporePipeline` (`workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`) | Per-sample `uBAM`/`modBAM`/`POD5` ingest, optional pluggable `POD5` basecall, `GoliathAlign` `MojoLongReadAlign` (NVIDIA + AMD + CPU) or `modBAM` check, long-read alignment QC, `GoliathExtractor --mod-bam` to `{contig}-{m6A,m4C,5mC}.h5`, `GoliathAlign` `MojoMotifProfile` to `motifs.h5`, extraction QC, and archive. |
| **Study lifecycle DomainProgram** | `BacterialMethylomeStudyLifecycle` (`workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`) | Locus-level MC/centroid/detector/mapper/enricher across `["m6A", "m4C", "5mC"]` (no blood cell deconvolution) **plus** cohort motif/phasevarion comparison (`pipeline.bacterial_motif_compare`) feeding downstream validation models. |

---

## 4. Core Biological & Data-Contract Unblockers

Code inspection across `GoliathOmics` and `GoliathExtractor` identified five short-read / human-CpG assumptions to extend without regressing existing WGBS, EM-Seq, cfDNA, or plant workflows:

### 4.1 HDF5 per-sample format (`methylation_data` & `METHYL_SAMPLE_DTYPE`)

- `GoliathExtractor` natively writes 1-based `pos: uint32`, `mC: uint16`, `uC: uint16`, `tnc: uint8` (`methylation_data`, Zstd filter `32015`), matching `METHYL_SAMPLE_DTYPE` (`packages/methylutils/methyl_utils/__init__.py`) with **zero coordinate or binary format mismatch** for `MethylSample`, `MethylCentroid`, and `MethylDetector`.
- Because one file holds one modification context (`{contig}-m6A.h5`, `{contig}-m4C.h5`, `{contig}-5mC.h5`), opposite strands modify complementary bases (`A` on `+` vs `T` on `-` for `m6A`; `C` on `+` vs `G` on `-` for `m4C`/`5mC`), so `(pos)` is unique per `(contig, context)` file:
  - `mC` stores modified call count (probability `ML >= mod_threshold`); `uC` stores canonical count (`ML` below canonical threshold or canonical base call).
  - `tnc` bit 7 (`STRAND_SHIFT`) preserves exact strand (`0 = '+'`, `1 = '-'`) — essential because bacterial Type I, Type III, and non-palindromic Type II RM motifs are hemi-methylated / strand-specific (never collapse strands).
  - `tnc` bits 5–6 use `UNKNOWN (3)` for backward compatibility, while HDF5 root attributes and per-context sidecars record `context` (`"m6A"` / `"m4C"` / `"5mC"`), `mod_code` (`"a"` / `"21839"` / `"m"`), `strand_specific: true`, `caller: "goliath_extractor_modbam"`, and `coord_base: 1`.
- `packages/methylutils/methyl_utils/pipeline_config.py` (`_sample_h5_qc_record`) already resolves `{chrom}-{ctx}.h5` for arbitrary context names.

### 4.2 Non-CpG context generalization

- Existing bisulfite mode in `GoliathExtractor` and `workers/methyl_worker/extract_runner.py` stays untouched for `CG` / `CHG` / `CHH`.
- Nanopore extraction adds `ALLOWED_NANOPORE_CONTEXTS = frozenset({"m6A", "m4C", "5mC", "5hmC"})`.
- Audit `packages/methylutils`, `packages/methylcentroid` (including `methyl_centroid/methyl_centroid_pair.py` and CLI help/validators), and `packages/methyldetector/create_all_models.py` for any hardcoded `["CG", "CHG", "CHH"]` checks so `{contig}-{m6A,m4C,5mC}.h5` and arbitrary prokaryotic chromosome/plasmid names (`NC_000913.3`, plasmid IDs) process cleanly end-to-end.

### 4.3 Long-read alignment QC (no paired-end / no bisulfite)

- Existing WGBS alignment QC (`packages/methylalignmentqc/methyl_alignment_qc/core/metrics_family.py` & `guardrails`) enforces `min_properly_paired_rate >= 0.90` and `bisulfite_conversion.enabled = True`, which always fail on native single-end Nanopore BAMs.
- Add `MetricsFamily.NANOPORE_LINEAR` (backed by `sample.nanopore_align_qc`) evaluating single-end long-read metrics: mapping rate, read-length N50, median base Q-score, supplementary/chimeric read rate, mean depth on reference contigs, and presence of `MM`/`ML` modification tags (`a`, `21839`, `m`).

### 4.4 Generalized extraction QC (`guardrails.py`)

- In `packages/methylextractionqc/methyl_extraction_qc/guardrails.py`, `evaluate_guardrails` currently requires `summary.cpg_weighted_mean_coverage`, expects `per_chromosome[chrom]["CG"]`, and restricts uniformity checks to `AUTOSOMAL_CHROMOSOMES = {"1".."22"}`.
- Parameterize `evaluate_guardrails` with `expected_contexts: Iterable[str] = ("CG",)` (preserving exact default behavior for all existing WGBS/EM-Seq/plant tests): when `expected_contexts` is `("m6A", "m4C", "5mC")` (from `extraction_qc` config), check weighted mean coverage and per-contig completeness across the configured contexts on prokaryotic chromosomes/plasmids, skip mammalian `CHH`/`CHG` caps, and skip human autosomal uniformity.

### 4.5 `uBAM` / linear `modBAM` / `POD5` ingress

- `workers/methyl_worker/fastq_source.py` (`sample.download_fastq`) filters strictly for FASTQ suffixes.
- Add `workers/methyl_worker/nanopore_source.py` (`sample.download_nanopore_reads`) supporting `MM`/`ML`-tagged `*.bam` (+ optional `*.bai`) or raw `*.pod5` directories over local `file`, S3, or Azure Blob via `workers/methyl_worker/cloud_transfer.py` and `packages/methyldomain/methyl_domain/storage_secrets.py` (preserving W13 `credential_ref` / G2 fail-closed behavior).

---

## 5. DomainProgram Topologies

### 5.1 Front-End SamplePrep: `SamplePrepNanoporePipeline`

File: `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`

```mermaid
flowchart TD
  IN["sample.download_nanopore_reads (uBAM, linear modBAM, or POD5)"] --> BC{"skipBasecall?"}
  BC -->|false| BASE["sample.nanopore_basecall (optional operator POD5 hook)"]
  BC -->|true| AL{"skipAlign?"}
  BASE --> AL
  AL -->|false| GA["sample.goliath_longread_align (GoliathAlign Mojo: NVIDIA, AMD, or CPU -> modBAM)"]
  AL -->|true| VB["sample.validate_mod_bam (check MM/ML + coordinate sort + .bai)"]
  GA --> AQC["sample.nanopore_align_qc"]
  VB --> AQC
  AQC --> QCG{"qcPass?"}
  QCG -->|false| FAIL_A["sample.archive_sample (qc_only) + cleanup + sample.qc_failed"]
  QCG -->|true| EXT["sample.goliath_mod_extract (GoliathExtractor --mod-bam -> contig-m6A/m4C/5mC.h5)"]
  EXT --> MOT["sample.goliath_motif_profile (GoliathAlign Mojo -> motifs.h5 + summary JSON)"]
  MOT --> EQC["sample.extraction_qc (m6A/m4C/5mC + contigs)"]
  EQC --> EQCG{"extractionQcPass?"}
  EQCG -->|true| ARC["sample.archive_sample (full) + delete raw/BAM"]
  EQCG -->|false| FAIL_E["sample.archive_sample (qc_only) + cleanup + sample.qc_failed"]
```

- All BAM-producing and BAM-consuming steps (`sample.goliath_longread_align`, `sample.validate_mod_bam`, `sample.nanopore_align_qc`, `sample.goliath_mod_extract`, `sample.goliath_motif_profile`, `sample.delete_bam`) use `DISPATCH_EXCLUSIVE_PINNED` or `DISPATCH_SAMPLE_PINNED` in `workers/methyl_worker/action_runtime.py` so large linear BAMs stay on worker-local scratch (`METHYL_LOCAL_TMP`).
- `sample.goliath_longread_align` and `sample.goliath_motif_profile` follow `GoliathAlign`'s `-device auto|nvidia|amd|cpu` contract so deployments run portably across NVIDIA CUDA, AMD HIP/ROCm, and CPU workers.
- There is no bisulfite `sample.trim_fastq` remediation loop (trimming read ends does not repair native signal or modification model failures).

### 5.2 Downstream Study Lifecycle: `BacterialMethylomeStudyLifecycle`

File: `workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`

```mermaid
flowchart LR
  PLAN["validation.plan_iterations"] --> MC["pipeline.centroid + pipeline.detector (per contig x m6A/m4C/5mC)"]
  MC --> STAB["validation.stability -> freeze"]
  STAB --> MAP["pipeline.mapper (prokaryotic GFF3/GTF, circular TSS window, no blood deconv)"]
  MAP --> ENR["pipeline.enricher (bacterial KEGG/GO/COG + STRING taxon)"]
  MOTS["Sample motifs.h5 (all cohorts)"] --> BACT["pipeline.bacterial_motif_compare (RM motifs & phasevarions)"]
  ENR --> VAL["validation.model_mc -> select_best_model -> post_model_validation"]
  BACT --> VAL
```

1. **Locus-level differential methylation:** Runs across `project.chromosomes` (bacterial chromosome + plasmids) and `project.contexts` (`["m6A", "m4C", "5mC"]`), omitting `pipeline.cell_deconvolution`. `pipeline.mapper` supports prokaryotic GFF3/GTF (`cds`, bacterial promoter window `-250..+50 bp` relative to TSS, circular contig boundary wrap-around, `enrich_disease: false`, optional operator AMR/virulence/trait TSV prior). `pipeline.enricher` uses a bacterial preset (configurable STRING taxon ID, KEGG/GO/COG GMTs; no human Open Targets / DisGeNET / CIS-BP).
2. **Motif-level & RM-system differential analysis (`pipeline.bacterial_motif_compare`):** Built on `packages/omicsfeatures` (`samples x features` matrix seam, analogous to `pipeline.rna_de_select` and `pipeline.protein_de_select`). Aggregates sample `motifs.h5` tables across cohorts to quantify per-motif cohort methylation fraction, motif gain/loss across RM systems, phase-variable methyltransferase (**phasevarion**) ON/OFF switching, and motif-stratified DMR summaries, optionally joining cross-strain/cross-species cohorts on canonical motif identity even when genome coordinates differ.

---

## 6. Typed ActionSpec Catalog, Capabilities & Security Guardrails

### 6.1 New Typed Actions

| Action name | Category | Dispatch | Capability / Runtime probe | ActionConfigKey | Meta owning class |
| --- | --- | --- | --- | --- | --- |
| `sample.download_nanopore_reads` | `sample_prep` | `DISPATCH_SAMPLE_AFFINITY` | `nanopore-download` (always) | — | `omics/Sample` |
| `sample.nanopore_basecall` | `sample_prep` | `DISPATCH_EXCLUSIVE_PINNED` | `nanopore.basecall_plugin` (optional operator plugin hook; off when `skipBasecall: true`) | `nanopore_basecall` | `omics/Sample` |
| `sample.goliath_longread_align` | `sample_prep` | `DISPATCH_EXCLUSIVE_PINNED` | `goliath_align.longread` (`GoliathAlign` Mojo `DeviceContext`: `nvidia` / `amd` / `cpu`) | `goliath_longread_align` | `omics/Sample` |
| `sample.validate_mod_bam` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore-qc` (`samtools`) | `nanopore_qc` | `omics/Sample` |
| `sample.nanopore_align_qc` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore-qc` (`samtools`) | `nanopore_qc` | `omics/Sample` |
| `sample.goliath_mod_extract` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `goliath_extractor.modbam` (`goliath-extractor` binary supporting `--mod-bam`) | `goliath_mod_extract` | `omics/Sample` |
| `sample.goliath_motif_profile` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `goliath_align.motif_profile` (`GoliathAlign` Mojo `DeviceContext`: `nvidia` / `amd` / `cpu`) | `goliath_motif_profile` | `omics/Sample` |
| `sample.delete_nanopore_reads` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore-cleanup` (always) | — | `omics/Sample` |
| `pipeline.bacterial_motif_compare` | `modeling` | `DEFAULT_ACTION_DISPATCH` | `bacterial-motif-compare` (always) | `bacterial_motif` | `omics/Study` |

Add `"nanopore_basecall"`, `"goliath_longread_align"`, `"nanopore_qc"`, `"goliath_mod_extract"`, `"goliath_motif_profile"`, and `"bacterial_motif"` to `ActionConfigKey` and `PROJECT_ACTION_CONFIG_KEYS` in `workers/methyl_worker/action_runtime.py`.

### 6.2 HIPAA / O0 Guardrails (Non-Negotiable)

- **W17 bounded output schemas (zero exemptions):** Every new `*Output` Pydantic model in `workers/methyl_worker/task_models/` must bound every top-level string field (`max_length`, `pattern`, or `Literal`/`enum`). `goliath-export-action-schemas --check schemas/actions/catalog.json` must pass with **zero Omics exemptions**.
- **W16 registered failure codes (no detail text):** All worker failure paths must raise/route through registered error codes (`-1`, `-3`, `-6`) and pass **no** detail text to `fail_task`.
- **W13 credential handling:** Storage access uses `FastqSourceLocation` / `SampleDestinationLocation` + `packages/methyldomain/methyl_domain/storage_secrets.py` (no plaintext keys in task payloads).
- **Timestamps & test hygiene:** All timestamps remain UTC (`*_at_utc`). No real clinical or patient data in code, fixtures, or docs — tests use synthetic IDs (`TST-0000-0001`..`TST-0000-0008`).
- **License & GoliathApp separation:** Zero ONT Public License v1.0 code or binaries committed or required; zero edits to `GoliathApp` or any `platform/*` class.

---

## 7. Multi-Species & Cross-Strain Configurability (Default: *E. coli*)

1. **Default site recipe (*E. coli* K-12 MG1655):**
   - `workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json`: pins `NC_000913.3` FASTA, `GCF_000005845.2` GFF3/GTF, `known_motifs_tsv` (`GATC` m6A Dam, `CCWGG` 5mC Dcm, `AACNNNNNNGTGC` / `GCACNNNNNNGTT` m6A EcoKI), STRING taxon `511145`.
   - Provisioning script: `scripts/download_ecoli_k12_mg1655.sh` (mirrors `scripts/download_arabidopsis_tair10.sh`).
2. **Operator override for any other bacterial strain/species:**
   - Any study or alternate site config overrides `reference_genome` (`fasta`, `gtf`/`gff3`), `chromosomes` (chromosome + plasmid contig names), `actionConfig.goliath_motif_profile.known_motifs_tsv`, `actionConfig.enricher.organism` / `string_species` / GMT path, and `actionConfig.mapper` prokaryotic feature/trait TSV — mirroring how soybean/maize/wheat override TAIR10 without touching Python.
   - **Cross-strain / cross-species comparisons:** `pipeline.bacterial_motif_compare` compares sample `motifs.h5` profiles by normalized IUPAC motif sequence + modification type (`m6A` / `m4C` / `5mC`), allowing multi-species or divergent-strain studies to run motif & phasevarion comparisons without requiring identical reference coordinates; when cohorts share the same reference assembly, locus-level `centroid` + `detector` + `mapper` run alongside motif comparison.

---

## 8. Phased Implementation Checklist Across Repositories

### Phase 1 — `GoliathOmics`: Analyte, Schemas, Procedure, Site Recipe & Modality Gate
- Add `workflow_engine/domain/analytes/bacterial_isolate.analyte.json` (`name: "bacterial_isolate"`, alias `"microbial_gdna"`, `molecular_class: "gDNA"`).
- Update `packages/methylutils/methyl_utils/analyte_profiles.py` (`ANALYTE_MOLECULAR_CLASS`, `normalize_primary_analyte`, `profile_for_analyte`).
- Update `schemas/config/procedure.schema.json` (`libraryProtocol` enum + `"nanopore_native"`, `useNanopore`).
- Update `workflow_engine/domain/pipeline_profiles.py` (`_PROCEDURE_SCOPE_BOOLS`: add `useNanopore`, `skipBasecall`, `skipAlign`).
- Update `workflow_engine/domain/modality_gate.py` (`bacterial_isolate` in `enforce_study_primary_analyte`, family inference, `METHYL_ONLY_ACTIONS`).
- Add `workflow_engine/domain/profiles/procedures/bacterial_ont_linear_motif.procedure.json`.
- Add `workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json`, `scripts/download_ecoli_k12_mg1655.sh`, and default *E. coli* RM motif TSV under `docs/examples/samd/bacterial-nanopore-methylome/`.

### Phase 2 — `GoliathExtractor` (MIT, C + `htslib`): `--mod-bam` H5 Extractor
- Implement `--mod-bam` mode using `htslib`'s `bam_parse_basemod()` / `bam_next_basemod()` to extract strand-preserved `A+a` (`m6A`), `C+21839` (`m4C`), and `C+m` (`5mC`) counts into `GoliathExtractor`'s 1-based `methylation_data` HDF5 files (`{contig}-{m6A,m4C,5mC}.h5`) and `{sample_id}.extraction_manifest.json` + context JSON sidecars.
- Respect `--min-mapq`, `--min-cov`, `--cap-cov`, `--mod-threshold` / `--canonical-threshold`, `--chrom-mapping`, and HDF5 Zstd filter `32015`.
- Add synthetic `MM`/`ML` BAM unit and integration tests under `GoliathExtractor/tests/`.

### Phase 3 — `GoliathAlign` (MIT, Mojo `DeviceContext`): `MojoLongReadAlign` + `MojoMotifProfile`
- Implement `MojoLongReadAlign` (linear long-read minimizer seeding, chaining, banded extension on Mojo `DeviceContext`: `nvidia` CUDA + `amd` HIP/ROCm + `cpu`) taking `uBAM` or FASTQ and emitting coordinate-sorted, indexed linear `modBAM` with all `MM`/`ML` tags preserved (optional MIT `minimap2 -ax map-ont -y` fallback).
- Implement `MojoMotifProfile` (GPU-accelerated bacterial IUPAC de novo RM-motif search & known-motif evaluation on `DeviceContext`: `nvidia` CUDA + `amd` HIP/ROCm + `cpu`) emitting `motifs.h5` (`omics_features` layout) + `motifs_summary.json`.
- Add CPU vs NVIDIA vs AMD parity tests on synthetic bacterial long reads (`GATC`, `CCWGG`, Type I bipartite motifs).

### Phase 4 — `GoliathOmics`: Actions, Workers, QC Generalization & DomainPrograms
- Add `workers/methyl_worker/task_models/nanopore_prep_models.py` and extend `pipeline_models.py` (`pipeline.bacterial_motif_compare`), with W17-bounded outputs and W16 registered error codes.
- Register all 9 actions and 6 `ActionConfigKey` values in `workers/methyl_worker/action_runtime.py`; export regenerated `schemas/actions/catalog.json` and `schemas/tasks/*.schema.json`.
- Register `goliath_align.longread`, `goliath_align.motif_profile`, `goliath_extractor.modbam`, and optional `nanopore.basecall_plugin` in `workers/methyl_worker/capabilities.py`.
- Implement worker runners: `nanopore_source.py` (`uBAM`/`modBAM`/`POD5` via `cloud_transfer.py` + `storage_secrets.py`), `nanopore_basecall_runner.py` (optional pluggable hook), `goliath_longread_align_runner.py`, `nanopore_qc_runner.py` (with `MetricsFamily.NANOPORE_LINEAR`), `goliath_mod_extract_runner.py`, and `goliath_motif_runner.py`.
- Generalize `packages/methylextractionqc/methyl_extraction_qc/guardrails.py` (`expected_contexts` + prokaryotic contigs) while preserving WGBS/EM-Seq/plant defaults.
- Audit and update `packages/methylcentroid`, `packages/methyldetector`, `packages/methylmapper` (prokaryotic GFF3/GTF promoter window + circular wrap-around), and `packages/methylenricher` (`bacterial-core` preset); implement `pipeline.bacterial_motif_compare` via `packages/omicsfeatures`.
- Author `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json` and `workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`; wire optional compile/deploy into `scripts/deploy_workflow_definitions.sh`.

### Phase 5 — Verification, Container Packaging & Docs
- Document `GoliathAlign` device (`nvidia` / `amd` / `cpu`) and `GoliathExtractor` version requirements (and optional `METHYL_NANOPORE_BASECALL_IMAGE` hook) in `scripts/platform_matrix.env`, `deploy/env/worker.env.example`, and `deploy/runpod/README.md`.
- Update `docs/ANALYTE_PROFILES.md`, `docs/operators/process-packs.md`, and add `docs/usage/26-bacterial-nanopore-methylome-pack.md`.

---

## 9. Verification & Test Plan

- **Synthetic mini-genome fixture (no real patient or clinical data):**
  - `TST_BACT_CHR1` (20 kb) + `TST_BACT_PLAS1` (5 kb), synthetic sample IDs `TST-0000-0001`..`TST-0000-0008`, planted `GATC` (`m6A`), `CCWGG` (`m4C` / `5mC`), and asymmetric Type I bipartite motif, packaged as synthetic `MM`/`ML`-tagged `uBAM` and aligned linear `modBAM`.
- **Automated coverage:**
  - `GoliathExtractor --mod-bam` -> `{contig}-{m6A,m4C,5mC}.h5` strand-bit preservation & 1-based coordinate round-trip through `MethylSample` -> `MethylCentroid` -> `MethylDetector`.
  - `GoliathAlign` `MojoLongReadAlign` (`uBAM` `MM`/`ML` tag preservation) & `MojoMotifProfile` (Type I / Type II RM motif recovery) across CPU, NVIDIA CUDA, and AMD HIP targets.
  - Both `skipBasecall=true` (`uBAM` + pre-aligned `modBAM`) and `skipBasecall=false` (mocked pluggable hook) paths in `SamplePrepNanoporePipeline`.
  - `sample.nanopore_align_qc`, generalized `sample.extraction_qc` (`expected_contexts`), and unchanged WGBS backward compatibility.
  - `pipeline.bacterial_motif_compare` cohort motif & phasevarion differential detection (including cross-strain comparison by motif).
  - `bacterial_isolate` / `microbial_gdna` analyte normalization, `bacterial_ont_linear_motif` procedure validation, and `modality_gate` pairing.
- **Required verification gates before any PR:**
  - `goliath-export-action-schemas --check schemas/actions/catalog.json` (exit `0`, zero exemptions)
  - `scripts/deploy_workflow_definitions.sh --dry-run` (clean compilation of both new DomainPrograms)
  - `pyrefly check` (0 new errors; `pyrefly-baseline.json` untouched)
  - `python -m pytest workers/tests -q` and `.github/workflows/pr.yml` schema/package test suites, plus `GoliathAlign` and `GoliathExtractor` test suites.
