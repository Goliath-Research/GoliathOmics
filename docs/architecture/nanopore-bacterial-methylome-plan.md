# Nanopore Bacterial Methylome (`m6A` / `m4C` / `5mC`) Domain Program Plan

> **Status:** Design & implementation plan (not yet implemented).  
> **Repository scope:** `GoliathOmics` only — **zero `GoliathApp` platform changes required**.

---

## 1. Goals & Confirmed Design Decisions

Extend `GoliathOmics` with an Oxford Nanopore (Dorado / modkit) signal-and-BAM front end and a **bacterial methylome** analyte (`m6A`, `m4C`, and `5mC` motif + locus biology), reusing the existing `methylation` process-pack engine (`pipeline.centroid`, `pipeline.detector`, `pipeline.mapper`, `pipeline.enricher`, `validation.*`, CAAS, and `samd_research`).

| Decision area | Confirmed choice |
| --- | --- |
| **Front-end input modes (v1)** | **Both** supported in v1: raw `POD5 -> Dorado` GPU basecalling + linear alignment (`skipBasecall: false`) **and** pre-basecalled linear `modBAM` (`MM`/`ML` tags) or unaligned `uBAM` (`skipBasecall: true`). |
| **Modification contexts** | **All three**: `["m6A", "m4C", "5mC"]` via Dorado `--modified-bases 6mA 4mC_5mC` (ChEBI/modkit codes `a` -> `m6A`, `21839` -> `m4C`, `m` -> `5mC`), strictly **strand-preserved** (never `--combine-strands`). |
| **Analyte (`cfg.analyte`)** | Canonical token **`bacterial_isolate`** (`molecular_class: "gDNA"`, matching the physical specimen-matrix rule in [Analyte profiles](../ANALYTE_PROFILES.md)), with **`microbial_gdna`** as first-class alias (plus `bacterial_gdna`, `bacteria`, `bacterial`, `microbial`, `prokaryote`, `bacterial_culture`). |
| **Reference & cross-species configurability** | Default committed site recipe for ***E. coli* K-12 MG1655** (`NC_000913.3` + `GCF_000005845.2` GFF3/GTF + `Dam`/`Dcm`/`EcoKI` motif TSV + STRING taxon `511145`). Genomes, plasmid contigs, GFF3/GTF annotations, known restriction-modification (RM) motif TSVs, and STRING taxons are **site- and study-configurable** so operators can run or compare against any bacterial strain or species with zero hardcoded species in Python. |

---

## 2. Process-Pack Placement

`GoliathOmics` layers modality, analyte, procedure, and application study packs ([Process packs](../operators/process-packs.md)):

| Layer | Bacterial Nanopore artifact | Role |
| --- | --- | --- |
| **Process modality** (`regulatory.primary_modality`) | `methylation` | Reuses `MethylSample`, `pipeline.centroid`, `pipeline.detector`, `pipeline.mapper`, `pipeline.enricher`, `validation.*`, and CAAS without modifying workflow engine internals. |
| **Analyte** (`regulatory.primary_analyte` -> `cfg.analyte`) | `bacterial_isolate` (`workflow_engine/domain/analytes/bacterial_isolate.analyte.json`) | Turns off bisulfite conversion QC, disables `properly_paired` paired-end flagstat requirements, disables cfDNA fragmentomics, disables blood cell deconvolution, and lifts mammalian CHG/CHH caps. |
| **Assay procedure** (`pipelineProcedure` -> `cfg.assay_procedure`) | `bacterial_ont_dorado_modkit` (`workflow_engine/domain/profiles/procedures/bacterial_ont_dorado_modkit.procedure.json`) | Sets `libraryProtocol: "nanopore_native"`, `alignmentMode: "nanopore_linear"`, `contexts: ["m6A", "m4C", "5mC"]`, `useNanopore: true`, and points to the two new DomainPrograms below. |
| **SamplePrep DomainProgram** | `SamplePrepNanoporePipeline` (`workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`) | Per-sample POD5/`modBAM` ingest, Dorado basecall/align or `minimap2 -y` align, long-read alignment QC, strand-preserved `modkit pileup` to `{contig}-{context}.h5`, `modkit motif` profiling to `motifs.h5`, extraction QC, and archive. |
| **Study lifecycle DomainProgram** | `BacterialMethylomeStudyLifecycle` (`workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`) | Locus-level MC/centroid/detector/mapper/enricher across `["m6A", "m4C", "5mC"]` (no blood cell deconvolution) **plus** cohort motif/phasevarion comparison (`pipeline.bacterial_motif_compare`) feeding downstream validation models. |

---

## 3. Core Biological & Data-Contract Unblockers

Code inspection across `GoliathOmics` identified five short-read / human-CpG assumptions that must be extended without regressing existing WGBS, EM-Seq, cfDNA, or plant workflows:

### 3.1 HDF5 per-sample format (`METHYL_SAMPLE_DTYPE` & `TNCBits`)

- In `packages/methylutils/methyl_utils/__init__.py`, per-sample chromosome/contig HDF5 files use `METHYL_SAMPLE_DTYPE`: `(pos: uint32, mC: uint32, uC: uint32, tnc: uint8)`, where `tnc` packs `tnc(5b) | context(2b: CG=0, CHG=1, CHH=2, UNKNOWN=3) | strand(1b: +=0, -=1)`.
- **Zero-break compatibility:** Because one file holds one modification context (`{contig}-m6A.h5`, `{contig}-m4C.h5`, `{contig}-5mC.h5`), opposite strands modify complementary bases (`A` on `+` vs `T` on `-` for `m6A`; `C` on `+` vs `G` on `-` for `m4C`/`5mC`), so `(pos)` is unique per `(contig, context)` file:
  - `mC` stores modkit `N_mod`; `uC` stores modkit `N_canonical`.
  - `tnc` bit 7 (`STRAND_SHIFT`) preserves exact strand (`0 = '+'`, `1 = '-'`) — essential because bacterial Type I, Type III, and non-palindromic Type II RM motifs are hemi-methylated / strand-specific (**never** run `modkit pileup --combine-strands`).
  - `tnc` bits 5–6 use `UNKNOWN (3)`, while HDF5 root attributes record `context` (`"m6A"` / `"m4C"` / `"5mC"`), `mod_code` (`"a"` / `"21839"` / `"m"`), `strand_specific=True`, `caller="dorado+modkit"`, and `coord_base`.
  - Note: Verify 0-based vs 1-based coordinate convention against `GoliathExtractor` and `MethylSample` readers before writing the converter so `pos` aligns with prokaryotic GFF3/GTF mapping.
- `packages/methylutils/methyl_utils/pipeline_config.py` (`_sample_h5_qc_record`) already formats `{chrom}-{ctx}.h5` for arbitrary context names.

### 3.2 Non-CpG context generalization

- Keep `workers/methyl_worker/extract_runner.py` (`GoliathExtractor`) strictly bisulfite (`CG` / `CHG` / `CHH`).
- Introduce `workers/methyl_worker/modkit_runner.py` with `ALLOWED_NANOPORE_CONTEXTS = frozenset({"m6A", "m4C", "5mC", "5hmC"})`.
- Audit `packages/methylutils`, `packages/methylcentroid` (including `methyl_centroid/methyl_centroid_pair.py` and CLI help/validators), and `packages/methyldetector/create_all_models.py` for any hardcoded `["CG", "CHG", "CHH"]` checks so `{contig}-{m6A,m4C,5mC}.h5` and arbitrary prokaryotic chromosome/plasmid names (`NC_000913.3`, plasmid IDs) process cleanly end-to-end.

### 3.3 Long-read alignment QC (no paired-end / no bisulfite)

- Existing WGBS alignment QC (`packages/methylalignmentqc/methyl_alignment_qc/core/metrics_family.py` & `guardrails`) enforces `min_properly_paired_rate >= 0.90` and `bisulfite_conversion.enabled = True`, which always fail on native single-end Nanopore BAMs.
- Add `MetricsFamily.NANOPORE_LINEAR` (backed by `sample.nanopore_align_qc`) evaluating single-end long-read metrics: mapping rate, read-length N50, median base Q-score, supplementary/chimeric read rate, mean depth on reference contigs, and presence of `MM`/`ML` modification tags (`a`, `21839`, `m`).

### 3.4 Generalized extraction QC (`guardrails.py`)

- In `packages/methylextractionqc/methyl_extraction_qc/guardrails.py`, `evaluate_guardrails` currently requires `summary.cpg_weighted_mean_coverage`, expects `per_chromosome[chrom]["CG"]`, and restricts uniformity checks to `AUTOSOMAL_CHROMOSOMES = {"1".."22"}`.
- Parameterize `evaluate_guardrails` with `expected_contexts: Iterable[str] = ("CG",)` (preserving exact default behavior for all existing WGBS/EM-Seq/plant tests): when `expected_contexts` is `("m6A", "m4C", "5mC")` (from `extraction_qc` config), check weighted mean coverage and per-contig completeness across the configured contexts on prokaryotic chromosomes/plasmids, skip mammalian `CHH`/`CHG` caps, and skip human autosomal uniformity.

### 3.5 Raw `POD5` & linear `modBAM` ingress

- `workers/methyl_worker/fastq_source.py` (`sample.download_fastq`) filters strictly for FASTQ suffixes.
- Add `workers/methyl_worker/nanopore_source.py` (`sample.download_nanopore_reads`) supporting raw `*.pod5` directories or pre-basecalled `*.bam` (+ optional `*.bai`) files over local `file`, S3, or Azure Blob via `workers/methyl_worker/cloud_transfer.py` and `packages/methyldomain/methyl_domain/storage_secrets.py` (preserving W13 `credential_ref` / G2 fail-closed behavior).

---

## 4. DomainProgram Topologies

### 4.1 Front-End SamplePrep: `SamplePrepNanoporePipeline`

File: `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`

```mermaid
flowchart TD
  IN["sample.download_nanopore_reads (POD5 or BAM/uBAM)"] --> BRANCH{"skipBasecall?"}
  BRANCH -->|false| DOR["sample.dorado_basecall_align (GPU, local linear modBAM)"]
  BRANCH -->|true| VAL["sample.validate_or_align_mod_bam (verify MM/ML or minimap2 -y)"]
  DOR --> AQC["sample.nanopore_align_qc"]
  VAL --> AQC
  AQC --> QCG{"qcPass?"}
  QCG -->|false| FAIL_A["sample.archive_sample (qc_only) + sample.qc_failed"]
  QCG -->|true| PILE["sample.modkit_pileup_h5 -> contig-m6A/m4C/5mC.h5"]
  PILE --> MOT["sample.modkit_motif_profile -> motifs.h5 + summary JSON"]
  MOT --> EQC["sample.extraction_qc (m6A/m4C/5mC + contigs)"]
  EQC --> EQCG{"extractionQcPass?"}
  EQCG -->|true| ARC["sample.archive_sample (full) + delete raw/BAM"]
  EQCG -->|false| FAIL_E["sample.archive_sample (qc_only) + cleanup + sample.qc_failed"]
```

- All BAM-producing and BAM-consuming steps (`sample.dorado_basecall_align`, `sample.validate_or_align_mod_bam`, `sample.nanopore_align_qc`, `sample.modkit_pileup_h5`, `sample.modkit_motif_profile`, `sample.delete_bam`) use `DISPATCH_EXCLUSIVE_PINNED` or `DISPATCH_SAMPLE_PINNED` in `workers/methyl_worker/action_runtime.py` so large linear BAMs stay on worker-local scratch (`METHYL_LOCAL_TMP`).
- There is no bisulfite `sample.trim_fastq` remediation loop (trimming read ends does not repair native signal or modification model failures).

### 4.2 Downstream Study Lifecycle: `BacterialMethylomeStudyLifecycle`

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

## 5. Typed ActionSpec Catalog, Capabilities & Security Guardrails

### 5.1 New Typed Actions

| Action name | Category | Dispatch | Capability / Runtime probe | ActionConfigKey | Meta owning class |
| --- | --- | --- | --- | --- | --- |
| `sample.download_nanopore_reads` | `sample_prep` | `DISPATCH_SAMPLE_AFFINITY` | `nanopore-download` (always) | — | `omics/Sample` |
| `sample.dorado_basecall_align` | `sample_prep` | `DISPATCH_EXCLUSIVE_PINNED` | `nanopore.dorado` (GPU + `METHYL_DORADO_IMAGE` + `samtools`) | `dorado` | `omics/Sample` |
| `sample.validate_or_align_mod_bam` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore.modbam-align` (`minimap2` + `samtools`) | `dorado` | `omics/Sample` |
| `sample.nanopore_align_qc` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore-qc` (`samtools`) | `nanopore_qc` | `omics/Sample` |
| `sample.modkit_pileup_h5` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore.modkit` (`METHYL_MODKIT_BIN` or `METHYL_MODKIT_IMAGE`) | `modkit` | `omics/Sample` |
| `sample.modkit_motif_profile` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore.modkit` (`METHYL_MODKIT_BIN` or `METHYL_MODKIT_IMAGE`) | `modkit` | `omics/Sample` |
| `sample.delete_nanopore_reads` | `sample_prep` | `DISPATCH_SAMPLE_PINNED` | `nanopore-cleanup` (always) | — | `omics/Sample` |
| `pipeline.bacterial_motif_compare` | `modeling` | `DEFAULT_ACTION_DISPATCH` | `bacterial-motif-compare` (always) | `bacterial_motif` | `omics/Study` |

Add `"dorado"`, `"modkit"`, `"nanopore_qc"`, and `"bacterial_motif"` to `ActionConfigKey` and `PROJECT_ACTION_CONFIG_KEYS` in `workers/methyl_worker/action_runtime.py`.

### 5.2 HIPAA / O0 Guardrails (Non-Negotiable)

- **W17 bounded output schemas (zero exemptions):** Every new `*Output` Pydantic model in `workers/methyl_worker/task_models/` must bound every top-level string field (`max_length`, `pattern`, or `Literal`/`enum`). `goliath-export-action-schemas --check schemas/actions/catalog.json` must pass with **zero Omics exemptions**.
- **W16 registered failure codes (no detail text):** All worker failure paths must raise/route through registered error codes (`-1`, `-3`, `-6`) and pass **no** detail text to `fail_task`.
- **W13 credential handling:** Storage access uses `FastqSourceLocation` / `SampleDestinationLocation` + `packages/methyldomain/methyl_domain/storage_secrets.py` (no plaintext keys in task payloads).
- **Timestamps & test hygiene:** All timestamps remain UTC (`*_at_utc`). No real clinical or patient data in code, fixtures, or docs — tests use synthetic IDs (`TST-0000-0001`..`TST-0000-0008`).
- **No GoliathApp modifications:** No edits to `GoliathApp` or any `platform/*` class.

---

## 6. Multi-Species & Cross-Strain Configurability (Default: *E. coli*)

1. **Default site recipe (*E. coli* K-12 MG1655):**
   - `workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json`: pins `NC_000913.3` FASTA, `GCF_000005845.2` GFF3/GTF, `known_motifs_tsv` (`GATC` m6A Dam, `CCWGG` 5mC Dcm, `AACNNNNNNGTGC` / `GCACNNNNNNGTT` m6A EcoKI), STRING taxon `511145`, and pre-staged Dorado model directory (`/work/models/dorado`).
   - Provisioning script: `scripts/download_ecoli_k12_mg1655.sh` (mirrors `scripts/download_arabidopsis_tair10.sh`).
2. **Operator override for any other bacterial strain/species:**
   - Any study or alternate site config overrides `reference_genome` (`fasta`, `gtf`/`gff3`), `chromosomes` (chromosome + plasmid contig names), `actionConfig.modkit.known_motifs_tsv`, `actionConfig.enricher.organism` / `string_species` / GMT path, and `actionConfig.mapper` prokaryotic feature/trait TSV — mirroring how soybean/maize/wheat override TAIR10 without touching Python.
   - **Cross-strain / cross-species comparisons:** `pipeline.bacterial_motif_compare` compares sample `motifs.h5` profiles by normalized motif sequence + modification type (`m6A` / `m4C` / `5mC`), allowing multi-species or divergent-strain studies to run motif & phasevarion comparisons without requiring identical reference coordinates; when cohorts share the same reference assembly, locus-level `centroid` + `detector` + `mapper` run alongside motif comparison.

---

## 7. Phased Implementation Checklist

### Phase 1 — Analyte, Schemas, Procedure, Site Recipe & Modality Gate
- Add `workflow_engine/domain/analytes/bacterial_isolate.analyte.json` (`name: "bacterial_isolate"`, alias `"microbial_gdna"`, `molecular_class: "gDNA"`).
- Update `packages/methylutils/methyl_utils/analyte_profiles.py` (`ANALYTE_MOLECULAR_CLASS`, `normalize_primary_analyte`, `profile_for_analyte`).
- Update `schemas/config/procedure.schema.json` (`libraryProtocol` enum + `"nanopore_native"`, `useNanopore`).
- Update `workflow_engine/domain/pipeline_profiles.py` (`_PROCEDURE_SCOPE_BOOLS`: add `useNanopore`, `skipBasecall`).
- Update `workflow_engine/domain/modality_gate.py` (`bacterial_isolate` in `enforce_study_primary_analyte`, family inference, `METHYL_ONLY_ACTIONS`).
- Add `workflow_engine/domain/profiles/procedures/bacterial_ont_dorado_modkit.procedure.json`.
- Add `workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json`, `scripts/download_ecoli_k12_mg1655.sh`, and default *E. coli* RM motif TSV under `docs/examples/samd/bacterial-nanopore-methylome/`.

### Phase 2 — Action Models, Catalog Export & Worker Capabilities
- Add `workers/methyl_worker/task_models/nanopore_prep_models.py` and extend `pipeline_models.py` (`pipeline.bacterial_motif_compare`), with W17-bounded outputs.
- Register all 8 actions and 4 `ActionConfigKey` values (`dorado`, `modkit`, `nanopore_qc`, `bacterial_motif`) in `workers/methyl_worker/action_runtime.py`.
- Register `nanopore.dorado` and `nanopore.modkit` capability probes and GPU markers in `workers/methyl_worker/capabilities.py`.
- Export and commit regenerated `schemas/actions/catalog.json` and `schemas/tasks/*.schema.json`.

### Phase 3 — Nanopore Runners & Generalized QC / Downstream Tools
- Implement `workers/methyl_worker/nanopore_source.py` (POD5/BAM/BAI ingress via `cloud_transfer.py` + `storage_secrets.py`).
- Implement `workers/methyl_worker/dorado_runner.py` (Dorado container basecall+align and `skipBasecall=true` `minimap2 -ax map-ont -y` / `MM`/`ML` validation).
- Add `MetricsFamily.NANOPORE_LINEAR` in `packages/methylalignmentqc/methyl_alignment_qc/core/metrics_family.py` and implement `workers/methyl_worker/nanopore_qc_runner.py`.
- Implement `workers/methyl_worker/modkit_runner.py` (`modkit pileup` -> strand-preserved `{contig}-{m6A,m4C,5mC}.h5` + `extraction_manifest.json`; `modkit motif search`/`evaluate` -> `motifs.h5` + `motifs_summary.json`).
- Generalize `packages/methylextractionqc/methyl_extraction_qc/guardrails.py` for `expected_contexts` & prokaryotic contigs.
- Audit and update `packages/methylcentroid`, `packages/methyldetector`, `packages/methylmapper` (prokaryotic GFF3/GTF promoter window + circular wrap-around), and `packages/methylenricher` (`bacterial-core` preset).
- Implement `pipeline.bacterial_motif_compare` using `packages/omicsfeatures`.

### Phase 4 — DomainPrograms, Deploy Wiring & Documentation
- Author `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json` and `workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`.
- Wire optional compilation & deploy of both DomainPrograms into `scripts/deploy_workflow_definitions.sh` (matching `RNA_PREP`/`PROT_PREP` handling) and confirm `scripts/sync_cfg_profiles_and_action_catalog.py` syncs `bacterial_isolate` + `bacterial_ont_dorado_modkit`.
- Document `METHYL_DORADO_IMAGE`, `METHYL_MODKIT_IMAGE` / `METHYL_MODKIT_BIN`, and `/work/models/dorado` offline model staging in `scripts/platform_matrix.env`, `deploy/env/worker.env.example`, and `deploy/runpod/README.md`.
- Update `docs/ANALYTE_PROFILES.md`, `docs/operators/process-packs.md`, and add `docs/usage/26-bacterial-nanopore-methylome-pack.md`.

### Phase 5 — Verification & Synthetic End-to-End Tests
- Add synthetic mini-genome fixtures (`TST_BACT_CHR1` 20 kb + `TST_BACT_PLAS1` 5 kb, sample IDs `TST-0000-0001`..`TST-0000-0008`, planted `GATC` m6A, `CCWGG` m4C/5mC, and asymmetric Type I motif — strictly synthetic, zero real data).
- Add automated tests covering:
  - BedMethyl -> `{contig}-{m6A,m4C,5mC}.h5` conversion (strand preservation, coordinates, `MethylSample` / `MethylCentroid` / `MethylDetector` round-trip).
  - Both `skipBasecall=false` (mocked Dorado) and `skipBasecall=true` (`modBAM`/`uBAM`) SamplePrep paths.
  - `sample.nanopore_align_qc`, generalized `sample.extraction_qc` (`expected_contexts`), and unchanged WGBS backward compatibility.
  - `pipeline.bacterial_motif_compare` cohort motif & phasevarion differential detection (including cross-strain comparison by motif).
  - `bacterial_isolate` / `microbial_gdna` analyte normalization, `bacterial_ont_dorado_modkit` procedure validation, and `modality_gate` pairing.
- Verification commands required before any PR:
  - `goliath-export-action-schemas --check schemas/actions/catalog.json` (exit `0`, zero exemptions)
  - `scripts/deploy_workflow_definitions.sh --dry-run` (clean compilation of both new DomainPrograms)
  - `pyrefly check` (0 new errors; `pyrefly-baseline.json` untouched)
  - `python -m pytest workers/tests -q` and `.github/workflows/pr.yml` schema/package test suites.
