# Alignment engines

SamplePrep has four `alignmentMode` values and five align executors. Linear Clara Parabricks and linear GoliathAlign share `sample.parabricks_fq2bam` and switch on `actionConfig.parabricks.engine`. Stock Giraffe, methylGrapher WGBS, and Nanopore linear long-read (`MojoLongReadAlign`) are separate actions. Science contracts for the GoliathAlign binaries live in the sibling [GoliathAlign](https://github.com/Goliath-Research/GoliathAlign) repository (`fq2bam-meth/`, `giraffe/`, `methylgrapher/`, `longread/`). That repository was named mojo-align. `GOLIATH_ALIGN_*` is canonical; `MOJO_ALIGN_*` remains a one-cycle alias. GoliathAlign does not reference GoliathApp or GoliathOmics. See [Dependency direction](../architecture/dependencies.md).

Start and pin rules: [Start a SamplePrep instance](../operators/start-sample-prep.md).

Container images are separate. GoliathAlign Mojo and the full GoliathOmics worker run from public `ghcr.io/goliath-research/goliath-worker`, which already contains the built Mojo programs and is not NVIDIA-only. Prebuilt AOT GPU targets in that image are NVIDIA `sm_80`, `sm_89`, and `sm_90`, plus AMD `gfx942` and `gfx1150`. Host AOT binaries use a portable CPU baseline (`x86-64-v3` on amd64, `generic` on arm64). That is the single public GHCR container package for GoliathOmics: anonymous `docker pull` is allowed, and only authorized personnel can push. Clara Parabricks runs from NVIDIA's `nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` container (or a local NVIDIA build of `deploy/workers/image/Dockerfile.clara`, which is not published to GHCR), which is NVIDIA-only. See [`deploy/workers/image/README.md`](../../deploy/workers/image/README.md).

## Mode matrix

| `alignmentMode` | Primary action | Engine the runner uses | Notes |
|-----------------|----------------|------------------------|-------|
| `linear` | `sample.parabricks_fq2bam` | GoliathAlign MojoFq2bamMeth when `engine` is `mojo` (runner default, `METHYL_PARABRICKS_ENGINE`) | `align_device` may be `cpu`. Defaults to `ghcr.io/goliath-research/goliath-worker:latest`. Uses FM-index (`METHYLGRAPHER_LINEAR_ENGINE=fm` on `${REF}.bwameth.c2t`) with pure-Mojo parallel `libdeflate` BGZF (`zlib` fallback) and GIL-free k-way BAM merging for tiled runs. Optional `library_protocol` enables WGBS-specific pairing/rescue strictly for WGBS/bisulfite libraries without changing EM-seq / enzymatic methylation runs. |
| `linear` | `sample.parabricks_fq2bam` | Clara Parabricks `fq2bam_meth` when `actionConfig.parabricks.engine` is `parabricks` | Optional NVIDIA-only fallback (NGC image). |
| `pangenome` | `sample.parabricks_giraffe` | Clara Parabricks giraffe → BAM | Stock (non-bisulfite) HPRC-style path. |
| `pangenome_wgbs` | `sample.methylgrapher_wgbs_align` then `sample.methylgrapher_wgbs_extract` | `align_engine` `cpu_vg` when unset (`_normalize_align_engine`). `gpu_giraffe` or `mojo_giraffe` when the procedure sets them. | Graph-aware GAF, then MethylCall. Clara giraffe does not emit that GAF. |
| `nanopore_linear` | `sample.goliath_longread_align` | GoliathAlign `MojoLongReadAlign` (`nvidia` / `amd` / `cpu` via Mojo `DeviceContext`) → linear `modBAM` | Preserves `MM`/`ML` native base-modification tags (`m6A`/`m4C`/`5mC`) for `sample.goliath_mod_extract` (`GoliathExtractor --mod-bam`) and `sample.goliath_motif_profile`. See [ch.26](26-bacterial-nanopore-methylome-pack.md). |

## Configuration surface

Workers consume **`resolvedConfig`** only (Universal Action Input Contract). Tunables live under:

- `actionConfig.parabricks` — linear / stock pangenome image, `engine` (`parabricks` or `mojo`), threads, references
- `actionConfig.methylgrapher_wgbs` — image (canonical `ghcr.io/goliath-research/goliath-worker:latest`), `engine`, `align_engine` (`cpu_vg`, `gpu_giraffe`, `mojo_giraffe`), `giraffe_device`, threads, graph assets

Site materialization (`METHYL_SITE_CONFIG` / `methyl-cfg`) supplies genome and image pins; profiles/procedures select `alignmentMode`. The goliath-test site seed (`scripts/default_methyl_site.json`, installed as `/work/site/methyl_site.json`) pins `reference_genome.fasta` to `linear/GRCh38/ensembl-116`, `actionConfig.parabricks.engine` to `mojo`, and `actionConfig.parabricks.image` to `ghcr.io/goliath-research/goliath-worker:latest`. Both GoliathAlign FM-index and optional Clara `fq2bam_meth` read the bwa-meth C2T index next to that FASTA (`${FASTA}.bwameth.c2t` plus `.amb`, `.ann`, `.bwt`, `.pac`, `.sa`).

Linear `engine=mojo` can write Bismark-style `XM:Z` / `XG:Z` when `actionConfig.parabricks.write_methylation_tags` is true (`METHYLGRAPHER_WRITE_METH_TAGS=1`). MethylExtractor and native MHL prefer those tags and fall back to sequence+`XG` when they are absent (Clara `fq2bam_meth` today). Default off except on `cfdna_emseq_mhl_survival`. See [workers/docs/parabricks.md](../../workers/docs/parabricks.md).

## Failure policy

- A DeviceContext failure on `pangenome_wgbs` stops that sample. The runner does not switch the sample to Clara Parabricks.
- Clara runs when `alignmentMode` is `linear` or `pangenome` and `actionConfig.parabricks.engine` is `parabricks`.
- Unset `methylgrapher_wgbs.align_engine` is `cpu_vg`. Procedures that want GPU Giraffe set `gpu_giraffe` or `mojo_giraffe`.

## Mode-aware QC

Alignment QC shares guardrails across modes and adds tool-family checks:

- Parabricks-family metrics for `linear` / `pangenome`
- methylGrapher-family provenance and conversion-rate checks for `pangenome_wgbs`

See [Sample prep and QC](03-sample-prep-and-qc.md) and [methylalignmentqc USAGE](../../packages/methylalignmentqc/docs/USAGE.md).

## Sibling science contracts (GoliathAlign)

| Document | Role |
|----------|------|
| `giraffe/docs/GIRAFFE_SPEC.md` | Native Mojo Giraffe GBZ → GAF contract for `pangenome_wgbs` |
| `fq2bam-meth/docs/LINEAR_FQ2BAM_SPEC.md` | MojoFq2bamMeth BAM + QC JSON contract for `linear` + `engine=mojo` |
| `fq2bam-meth/docs/LINEAR_ENGINES.md` | FM-index default (`engine=fm`) vs frozen k-mer `parity` / experimental `speed` |
| `giraffe/docs/PHASE0_GH200_ALIGN.md` | Why Parabricks `pbrun giraffe` cannot emit science GAF |
| `giraffe/docs/BENCHMARK_GIRAFFE.md` | Operator wall-time / parity gates vs `vg` |
| `fq2bam-meth/docs/BENCHMARK_FQ2BAM_METH.md` | Clara vs Mojo linear bakeoff gates |
| `giraffe/docs/ROCM_GIRAFFE_GATES.md` | AMD ROCm image and host gates |

Clone path on developer hosts is typically alongside this repo (`../GoliathAlign`). Set `GOLIATH_ALIGN_ROOT` to that checkout (`MOJO_ALIGN_ROOT` and `../mojo-align` still work for one cycle). The canonical multi-arch worker image bundling prebuilt `GoliathAlign` Mojo binaries (`goliath-align`, with `methylGrapher` compatibility shim), `GoliathExtractor`, and the `GoliathOmics` worker venv is built from [`deploy/workers/image/Dockerfile`](../../deploy/workers/image/Dockerfile) and documented under [`deploy/workers/image/README.md`](../../deploy/workers/image/README.md). The in-container install prefix is `/opt/goliath-align`. Env knobs use the `GOLIATH_ALIGN_*` family (one-release dual-read of deprecated `MOJO_ALIGN_*`, which itself still reads `METHYLGRAPHER_MOJO_*`).

## Related

- [SamplePrep tooling](../architecture/sample-prep-tooling.md)
- [Start a SamplePrep instance](../operators/start-sample-prep.md)
- [Tool requirements](../contracts/omics-tool-requirements.md)
- [workers/docs/parabricks.md](../../workers/docs/parabricks.md)
