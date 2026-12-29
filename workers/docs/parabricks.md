# Parabricks (linear WGBS Align)

1. **Host `pbrun`** (`METHYL_PARABRICKS_MODE=host` or auto when `pbrun` is on PATH) — goliath-worker image `FROM nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (see `deploy/workers/image/`). No nested Docker.
2. **Docker `pbrun`** (legacy SSH VMs) — `docker run --gpus all` with `METHYL_PARABRICKS_IMAGE` when host `pbrun` is absent.
3. **MojoFq2bamMeth** (`actionConfig.parabricks.engine=mojo`) — methylgrapher image.

# Linear WGBS Align: Clara Parabricks or MojoFq2bamMeth

This path is selected by **explicit** `alignmentMode: linear` (or stock `pangenome` for Giraffe) — never as an automatic fallback when `pangenome_wgbs` native-Mojo fails. Sample prep alignment (`sample.parabricks_fq2bam`) runs **either**:

1. **GoliathAlign `MojoFq2bamMeth`** (`actionConfig.parabricks.engine=mojo`, **default**) — portable NVIDIA/AMD/CPU inside public `ghcr.io/goliath-research/goliath-worker:latest` (host or Docker).
2. **NVIDIA Clara Parabricks `fq2bam_meth`** (`actionConfig.parabricks.engine=parabricks`, **optional NVIDIA fallback**) — NGC image or host `pbrun`.

Implementation: [`methyl_worker/parabricks_runner.py`](../methyl_worker/parabricks_runner.py). Dual-Align strategy: [`docs/architecture/mojo-multi-gpu-dual-align.md`](../../docs/architecture/mojo-multi-gpu-dual-align.md). Canonical multi-arch worker image: [`deploy/workers/image/README.md`](../../deploy/workers/image/README.md).

## Prerequisites

### Clara (`engine=parabricks`)

- NVIDIA GPU driver + `nvidia-smi`
- **goliath-worker** (preferred): host `pbrun` from Clara base; no nested Docker
- Legacy SSH VMs: [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) + `METHYL_PARABRICKS_IMAGE` (NGC license)
- **samtools** on the worker host PATH (methyl_qc flagstat)

### Mojo (`engine=mojo`)

- CUDA **or** ROCm host (or CPU-only with `align_device=cpu`)
- Canonical worker image (`ghcr.io/goliath-research/goliath-worker:latest`) with prebuilt `goliath-align` + `samtools` (see [`deploy/workers/image/README.md`](../../deploy/workers/image/README.md))
- ROCm: see [`docs/deployment/worker-rocm.md`](../../docs/deployment/worker-rocm.md)

## Configuration (site / profile → resolvedConfig)

Prefer the site pin `actionConfig.parabricks.image` (goliath-test: `ghcr.io/goliath-research/goliath-worker:latest` with `engine: "mojo"` in `scripts/default_methyl_site.json`). `GOLIATH_ALIGN_IMAGE` overrides the Mojo image; `METHYL_PARABRICKS_IMAGE` overrides the optional Clara image. The linear reference pin is `reference_genome.fasta` = `linear/GRCh38/ensembl-116`.

Before `pbrun fq2bam_meth`, the runner requires all six bwa-meth C2T siblings of that FASTA: `${FASTA}.bwameth.c2t`, `.c2t.amb`, `.c2t.ann`, `.c2t.bwt`, `.c2t.pac`, `.c2t.sa`. A missing file fails with its path. A plain BWA index of the FASTA is not used.

```json
"parabricks": {
  "engine": "mojo",
  "align_device": "auto",
  "image": "ghcr.io/goliath-research/goliath-worker:latest",
  "bwa_threads": 32,
  "write_methylation_tags": true
}
```

`write_methylation_tags` is a Mojo-only env (`METHYLGRAPHER_WRITE_METH_TAGS=1`) that annotates the BAM with Bismark-style `XM:Z` / `XG:Z` after align. Native MHL / MethylExtractor prefer those tags and fall back to sequence+`XG` when they are absent (Clara `fq2bam_meth` today). Default off except on the `cfdna_emseq_mhl_survival` procedure.

Clara rollback:

```json
"parabricks": {
  "engine": "parabricks",
  "image": "nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1",
  "gpu_flags": "--gpus all",
  "bwa_threads": 16
}
```

Legacy env (local/dev only): `METHYL_PARABRICKS_IMAGE`, `METHYL_PARABRICKS_ENGINE`, `METHYL_PARABRICKS_GPU_FLAGS`, `METHYL_PARABRICKS_BWA_THREADS`.

## Smoke test

```bash
export METHYL_PARABRICKS_IMAGE=nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1
./scripts/verify_parabricks.sh
```

## Outputs

Under `{sampleDir}`:

- `{sampleId}.bam` — input to `sample.methyl_extract`
- `{sampleId}.qc-metrics.tar` — input to `sample.methyl_qc`
- `{sampleId}.json` — Parabricks-shaped metrics (Mojo emits MVP subset; see [`docs/reference/mojo-fq2bam-meth-parity.md`](../../docs/reference/mojo-fq2bam-meth-parity.md))

See [`workflow_engine/contract/sample_prep_capabilities.md`](../../workflow_engine/contract/sample_prep_capabilities.md).


## Local scratch

WGBS FASTQ.gz files are larger than 25 GB each. Stage them, the BAM, and Parabricks tmp on container-local disk (`METHYL_LOCAL_TMP`, default `/tmp/methyl-pb`). `/work` is the shared mount and is not scratch. The worker profile `local_disk_gb` (default 200, minimum 150) is the container disk requested at create time. Boot runs `scripts/check_local_scratch.sh` before GoliathExtractor, GoliathAlign, and the venv are installed, and refuses to start when free space is below `METHYL_LOCAL_TMP_MIN_GB` (default 60). The 150 GB minimum leaves that 60 GB floor after those installs.

## Host mode (goliath-worker)

On `ghcr.io/goliath-research/goliath-worker`, Clara `pbrun` is on PATH
(`METHYL_PARABRICKS_MODE=host|auto`). GoliathAlign / MojoFq2bamMeth /
`pangenome_wgbs` use host `methylGrapher` installed automatically from the
release tarball `goliath-align-host-linux-amd64-jammy.tar.gz` on every boot
(`goliath_align_local.sh` → local disk; `METHYL_METHYLGRAPHER_MODE=host|auto`).
Nested docker is not used. ConversionRate sidecar also prefers host mode.
