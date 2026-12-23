# Bacterial Nanopore Methylome Pack (`m6A` / `m4C` / `5mC`)

Bacterial epigenomics ships on the DNA-methylation process pack using the **`bacterial_isolate`** analyte (alias `microbial_gdna`) and assay procedure **`bacterial_ont_linear_motif`**. It extends GoliathOmics from bisulfite/enzymatic human CpG panels to native Nanopore single-molecule long-read methylation across **`m6A`**, **`m4C`**, and **`5mC`** contexts, preserving strand specificity and calling restriction-modification (RM) motifs and phasevarion dynamics.

Committed example pack: [`docs/examples/samd/bacterial-nanopore-methylome/`](../examples/samd/bacterial-nanopore-methylome/README.md).

## Licensing and hardware portability

- **100% MIT open-source stack:** Nanopore sample prep and motif discovery run through MIT-licensed **GoliathAlign** (`MojoLongReadAlign` + `MojoMotifProfile` via Mojo `DeviceContext`) and MIT-licensed **GoliathExtractor** (`--mod-bam` via `htslib`).
- **GPU & CPU portable:** `device` (`"auto"`, `"nvidia"`, `"amd"`, `"cpu"`) runs natively on NVIDIA CUDA GPUs, AMD ROCm/HIP GPUs, or portable CPUs without proprietary vendor lock-in.
- **Zero ONT Public License v1.0 bundled:** GoliathOmics never bundles Dorado models, ONT weights, or ONT Public License v1.0 code. Default runs ingest basecalled `MM`/`ML`-tagged `uBAM` or aligned linear `modBAM`. If an operator processes raw `POD5` directories (`skipBasecall: false`), they supply their own licensed basecaller via `METHYL_NANOPORE_BASECALL_IMAGE` or `METHYL_NANOPORE_BASECALL_BIN`.

## Prokaryotic methylome biology

Unlike mammalian WGBS/EM-Seq (where nearly all signal is CpG `5mC` and non-CpG signal >2% flags incomplete bisulfite conversion), bacterial genomes carry functional DNA modifications in all three bacterial marks:

| Modification | `MM`/`ML` tag | Extracted H5 context | Example *E. coli* / bacterial motifs | Biological role |
|---|---|---|---|---|
| `N6`-methyladenine | `A+a` | `m6A` | `GATC` (Dam), `AACNNNNNNGTGC` (EcoKI Type I) | Replication timing, phasevarion switching, host defense |
| `N4`-methylcytosine | `C+21839` | `m4C` | Strain-specific Type II/III RM motifs | Restriction-modification defense, transcription |
| `5`-methylcytosine | `C+m` | `5mC` | `CCWGG` (Dcm) | Stationary-phase regulation, mobile-element silencing |

Every context is **strictly strand-preserved** (`strand_specific: true`): hemimethylated states and strand-biased Type I/III motifs remain separated on forward (`+`) vs reverse (`-`) strands inside `{contig}-{context}.h5`.

## Input paths in `SamplePrepNanoporePipeline`

`bacterial_ont_linear_motif` pins `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`:

```mermaid
flowchart LR
  DL["sample.download_nanopore_reads"] --> BC{"skipBasecall?"}
  BC -->|false| PLUGIN["sample.nanopore_basecall (POD5 plugin hook)"]
  BC -->|true| ALN{"skipAlign?"}
  PLUGIN --> ALN
  ALN -->|false| GLA["sample.goliath_longread_align (MojoLongReadAlign)"]
  ALN -->|true| VAL["sample.validate_mod_bam (samtools)"]
  GLA --> QC["sample.nanopore_align_qc (MetricsFamily.NANOPORE_LINEAR)"]
  VAL --> QC
  QC --> EXT["sample.goliath_mod_extract (GoliathExtractor --mod-bam)"]
  EXT --> MOTIF["sample.goliath_motif_profile (MojoMotifProfile)"]
  MOTIF --> EQC["sample.extraction_qc (expected_contexts: m6A/m4C/5mC)"]
  EQC --> ARC["sample.archive_sample"]
```

- **Default (`skipBasecall: true, skipAlign: false`):** Operator supplies MinKNOW/Dorado `MM`/`ML`-tagged `uBAM` (or FASTQ); `MojoLongReadAlign` performs linear long-read alignment while preserving `MM`/`ML` modification tags.
- **Pre-aligned linear `modBAM` (`skipBasecall: true, skipAlign: true`):** `sample.validate_mod_bam` verifies coordinate sort order, index presence, and `MM`/`ML` tags via `samtools` before QC and extraction.
- **Raw `POD5` hook (`skipBasecall: false`):** Dispatches to capability `nanopore.basecall_plugin` only when configured by the operator.

## Default *E. coli* K-12 MG1655 site provisioning

Provision the default *E. coli* K-12 MG1655 (`NC_000913.3` / `GCF_000005845.2`) reference, GFF3/GTF/GenBank annotation, and known RM motif table once per cluster. The same two roots hold later microbial species and strains:

```text
/work/genomes/linear/<species-strain>/<assembly>/       polished FASTA
/work/genomes/annotation/<species-strain>/<assembly>/   GFF3, GTF, GenBank
```

Those trees are the shared working copy of `s3://goliath-omics/genomes/` on myQNAPCloud.

```bash
scripts/download_ecoli_k12_mg1655.sh
scripts/sync_genomes_to_s3.sh --only linear/ecoli-k12-mg1655/refseq-asm584v2
scripts/sync_genomes_to_s3.sh --only annotation/ecoli-k12-mg1655/refseq-asm584v2
export METHYL_SITE_CONFIG=workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json
```

On a Windows workstation those Linux scripts run in Docker Desktop.

Workers stay isolated from NCBI, ENA, and public AWS buckets. The operator provisions the locked Phase I public assemblies and raw reads once, then stores them on myQNAPcloud. Long-term S3 keys are read from OpenBao (`goliath-kv`, path `goliath/shared/storage/myqnapcloud-one/reference`). Provision parameters are a JSON document mapped to `Phase1ProvisionConfig`, with CLI flags for the same fields. OpenBao token and AppRole secret-id values stay in 0600 files named by that config. Re-runs skip objects that are already present:

```bash
scripts/provision_phase1_public_assets.sh --config scripts/phase1_provision.example.json --genomes-only
scripts/provision_phase1_public_assets.sh --config scripts/phase1_provision.example.json --raw-only
```

Raw POD5/FAST5 land under `s3://goliath-omics/raw/dhs271-002-phase1/<sample_id>/`. Assemblies use the same `linear/` and `annotation/` genome roots as MG1655. SC419/SC452/SC469 GenBank GCA records contain sequence only, so the provisioner also stores the sequence-identical RefSeq `GCF_` FASTA, GenBank, GFF3, and GTF. RefSeq contig IDs use the `NZ_` prefix; align and annotate against that matching pair.

Committed example files under `docs/examples/samd/bacterial-nanopore-methylome/`:

- `project_Control_vs_Treatment_ecoli.json` — manifest with `primary_analyte: "bacterial_isolate"`, `chromosomes: ["NC_000913.3"]`, `contexts: ["m6A", "m4C", "5mC"]`
- `context_ecoli_nanopore.json` — binds `pipelineProcedure: "bacterial_ont_linear_motif"`, prokaryotic promoter window `-250..+50 bp`, circular wrap-around, `bacterial-core` enricher preset, and STRING taxon `511145`
- `data/ecoli_k12_known_motifs.tsv` — known Dam (`GATC`), Dcm (`CCWGG`), and EcoKI bipartite Type I motifs

## Configuring another bacterial strain or species

GoliathOmics is species-agnostic. To run any other bacterium (for example *Pseudomonas aeruginosa*, *Staphylococcus aureus*, *Klebsiella pneumoniae*, or a custom plasmid-bearing isolate):

1. Update `chromosomes` in your project manifest to match the chromosome and plasmid contig names in your FASTA (e.g., `["TST_BACT_CHR1", "TST_BACT_PLAS1"]`).
2. Copy [`context_custom_species_override.example.json`](../examples/samd/bacterial-nanopore-methylome/context_custom_species_override.example.json) or set your site manifest keys:
   - `reference_genome.fasta` / `actionConfig.goliath_longread_align.reference_fasta`
   - `annotation.gff3` or `annotation.gtf` / `actionConfig.mapper.gff3` (or `gtf`)
   - `actionConfig.goliath_motif_profile.known_motifs_tsv` (optional organism-specific RM motif table)
   - `actionConfig.enricher.organism` and `actionConfig.enricher.string_species` (NCBI taxon ID)
3. Keep `actionConfig.goliath_mod_extract.contexts` as `["m6A", "m4C", "5mC"]` (or subset if studying only `m6A`).

### Cross-strain and cross-species comparisons

`BacterialMethylomeStudyLifecycle` (`workflow_engine/domain/fixtures/bacterial_methylome_study_lifecycle.program.json`) supports both single-reference locus analysis and cross-strain comparisons:

- **Shared reference cohorts:** Extract locus-level `{contig}-{m6A,m4C,5mC}.h5` -> `MethylCentroid` -> `MethylDetector` (DML/DMR calls across control vs treated/resistant isolates) -> prokaryotic `MethylMapper` (`CDS` fallback, `-250..+50 bp` TSS promoter window, circular contig origin wrap-around) -> `bacterial-core` enricher, in parallel with cohort motif comparison.
- **Cross-strain / multi-species cohorts:** `pipeline.bacterial_motif_compare` compares `{sample_id}.motifs.h5` profiles across cohorts joined by canonical IUPAC motif sequence and modification mark (`compare_by: "motif_sequence"`), flagging:
  - **RM gain / loss events** (`motif` present/methylated in one group and hypomethylated or absent in another), and
  - **Phasevarion switching** (high inter-isolate variance or range within a cohort for variable Type I/III methyltransferase motifs).

Note that mammalian blood cell deconvolution (`sample.cell_deconvolution`) is omitted from `BacterialMethylomeStudyLifecycle`.

### Stage 1 natural-envelope bring-up

The temporary Stage 1 path reuses `SamplePrepNanoporePipeline` `{sample_id}.motifs.h5` outputs. It does not run the locus-level centroid/detector lifecycle.

Procedure `bacterial_ont_natural_envelope` pins:

- sample prep: `workflow_engine/domain/fixtures/sample_prep_nanopore.program.json`
- study program: `workflow_engine/domain/fixtures/bacterial_natural_envelope_study.program.json` (`BacterialNaturalEnvelopeStudy`)

`BacterialNaturalEnvelopeStudy` runs:

1. `pipeline.bacterial_motif_compare` as a strain-confounding check on the same motif tables.
2. `pipeline.bacterial_natural_envelope`, which fits a one-class envelope on natural/environmental samples and scores laboratory queries.

Natural vs laboratory cohorts are resolved from project group labels (`environmental` / `natural` vs `laboratory` / `lab`). `validation_partitions.development_train` and `locked_test` split natural train vs holdout. Chemistry is detected and corrected from processed R9.4.1 and R10.4.1 reference methylomes (`actionConfig.bacterial_envelope.r9_reference_dirs` / `r10_reference_dirs`, plus the matching WGA floors and optional MG1655 bridge dirs). A new sample is assigned to the closer chemistry reference; alignment-QC `median_qscore` is only a fallback. Optional `metadata_csv` may supply `strain` and `growth_condition` for within-strain condition shifts. `m4C` stays in the envelope: K-12 is largely `m4C`-negative, while natural isolates carry strain-specific Type II/III `m4C` motifs that help flag a laboratory query as outside the natural repertoire. R9.4.1 `m4C` occupancy is noisier than R10.4.1, so motif presence/absence is the primary `m4C` signal. The claim boundary remains: Stage 1 one-class natural-envelope feasibility score (`n_lab=1`); not a validated two-class origin classifier.

## Worker configuration reference

See [`scripts/platform_matrix.env`](../../scripts/platform_matrix.env), [`deploy/env/worker.env.example`](../../deploy/env/worker.env.example), and [`deploy/runpod/README.md`](../../deploy/runpod/README.md) for `GOLIATH_ALIGN_IMAGE` / `GOLIATH_ALIGN_BIN`, `GOLIATH_EXTRACTOR_BIN`, and optional `METHYL_NANOPORE_BASECALL_IMAGE` deployment pins.
