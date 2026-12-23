# DHS271-002 — Goliath bacterial methylome capability inventory

Inventory date: **21 Dec 2026**. Read from the local trees `C:\Work\GoliathOmics`, `C:\Work\GoliathAlign`, and `C:\Work\GoliathExtractor`. This is a proposal-claim boundary, not a performance report. Phase I design notes: `DHS-phase1-sample-panel.md` and `DHS-technical-questions.md`.

The Dec 8 proposal drafts treated the microbial pipeline as planned. That is no longer accurate. The leftover architecture note `docs/architecture/nanopore-bacterial-methylome-plan.md` still says “not yet implemented”; usage docs, fixtures, workers, and tests now describe a shipped research pack.

## What now exists

| Layer | Artifact | What it does |
|---|---|---|
| Analyte / procedure | `bacterial_isolate` (alias `microbial_gdna`); procedure `bacterial_ont_linear_motif` | Pins Nanopore native library protocol, `nanopore_linear` alignment, contexts `m6A`/`m4C`/`5mC` |
| Sample prep | `SamplePrepNanoporePipeline` (`sample_prep_nanopore.program.json`, 19 steps) | Download uBAM / linear modBAM / POD5; optional operator-supplied basecall hook (`skipBasecall=true` by default); `MojoLongReadAlign` or `validate_mod_bam`; Nanopore align QC; `GoliathExtractor --mod-bam`; `MojoMotifProfile`; extraction QC; archive |
| Study lifecycle | `BacterialMethylomeStudyLifecycle` | Locus-level centroid / detector / mapper / enricher across bacterial contigs and the three contexts, plus `pipeline.bacterial_motif_compare`. Blood cell deconvolution is omitted |
| Long-read align | GoliathAlign `MojoLongReadAlign` | Linear long-read alignment; copies `MM`/`ML` tags; Mojo `DeviceContext` |
| Modification extract | GoliathExtractor `--mod-bam` (release 2026.12.1) | Strand-preserved `{contig}-{m6A,m4C,5mC}.h5` from coordinate-sorted modBAM; chromosomes and plasmids |
| Motif profile | GoliathAlign `MojoMotifProfile` | IUPAC motif scan on both strands; `{sample_id}.motifs.h5` and summary JSON |
| Cohort compare | `omics_features.bacterial_motif.run_bacterial_motif_compare` | Motif-sequence join across cohorts; RM gain/loss; phasevarion flag from within-cohort variance/range; Welch test + BH FDR; optional cross-validated balanced accuracy |
| Default *E. coli* recipe | `site_ecoli_k12_mg1655.example.json`; `ecoli_k12_known_motifs.tsv` | Dam `GATC` m6A, Dcm `CCWGG` 5mC, EcoKI bipartite m6A |
| Species swap | `context_custom_species_override.example.json` | Other FASTA / GFF3 / motif table / STRING taxon |
| License | MIT GoliathAlign + MIT GoliathExtractor | Dorado / modkit / ONT Public License v1.0 code is not bundled. POD5 basecalling, if used, is an operator-supplied licensed binary |
| Hardware documented | GoliathAlign `docs/platforms.md` | Direct hardware testing: CPU, NVIDIA, AMD. Plugin names (`qualcomm`, `opencl`, and others) are dispatch targets without hardware results |
| Tests | `workers/tests/test_nanopore_bacterial_phase4.py`; GoliathAlign `longread/tests/`; GoliathExtractor `tests/integration/test_mod_bam_extraction.py` | Synthetic contigs and `TST-*` sample IDs. Example pack claim boundary: “Microbial research methylome pack; non-clinical.” `allow_clinical_performance_claims: false` |

Default ingest path: operator supplies already basecalled `MM`/`ML`-tagged uBAM or FASTQ (`skipBasecall=true`, `skipAlign=false`). Pre-aligned linear modBAM is accepted with `skipAlign=true`.

## What Phase I still has to prove

These items are the feasibility work. They are not current product claims.

- A usable **laboratory vs environmental** discrimination signal on real public or newly generated *E. coli* native-methylation data.
- An **origin-vs-condition stability filter**. The bacterial lifecycle already runs locus-level `validation.stability`. That is methylation-call stability across study iterations. It is not yet a filter that scores features by origin sensitivity versus growth-condition sensitivity.
- **Bacterial origin deconvolution.** Estimate strain motif repertoire, condition occupancy, chemistry, and coverage from an incoming sample; subtract those components; classify residual origin. Human M-value residualization (`pipeline.residualize_fit`) and cell-type deconvolution exist for other assays. The bacterial pack omits blood deconvolution. Bacterial origin deconvolution is Phase I work.
- A **plain origin classifier** on the public lock would learn MG1655 versus SC strains. Motif compare can report cross-validated balanced accuracy when both classes have n≥2. With the locked laboratory n=1, `_cross_validated_balanced_accuracy` returns no score. That public comparison is a strain-confounding check, not an origin result.
- **Calibrated abstention** when residual origin signal collapses under strain or condition holdout.
- **modFDR** control as a named caller-evaluation step. Extractor thresholds exist (`--mod-threshold 0.75`, `--canonical-threshold 0.25`). A Phase I modFDR protocol is still to be written and executed.
- Low-input, degraded, and mixed-sample stress tests.
- Confirmed public accessions for a true environmental class. The sample-panel file still lists sources that need host confirmation. SRA/ENA `isolation_source` query has not been recorded.
- Any Figure 1 from real *E. coli* nanopore methylomes. Current example IDs are synthetic (`TST-0000-0001` …).

## Language to use in the proposal

**Safe to claim as existing research software**

- Native Nanopore bacterial methylome workflow for `m6A`, `m4C`, and `5mC`, strand-preserved.
- RM motif and phasevarion comparison, including cross-strain join on motif sequence.
- MIT stack; species-configurable references; default *E. coli* K-12 MG1655 recipe.
- Database-governed GoliathOmics execution (workers do not open PostgreSQL).
- Direct hardware testing of GoliathAlign on CPU, NVIDIA, and AMD.

**Claim only after a real run, with provenance**

- Mapping rate, motif recovery, Dam/Dcm/EcoKI concordance, runtime, or any AUROC / balanced accuracy on public *E. coli* data.

**Leave unclaimed**

- Validated pathogen-origin classifier.
- Three-class environmental / laboratory / engineered operational capability.
- Detection of real engineered or weaponized agents.
- HIPAA compliance or certification. If platform security is mentioned at all, use “HIPAA-aligned safeguards.” Phase I samples for this topic are bacterial and public/non-human.
- Clara speedup, Qualcomm or other untested-plugin results, and the unfinished 53.3M-read BAM-gather retime. Those belong to the human WGBS aligner story, not this topic.
