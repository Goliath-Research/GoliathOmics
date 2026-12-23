# goliath-worker container images

SamplePrep aligners and extractors run as **host binaries inside the worker container** — no nested Docker, keeping BAM scratch strictly worker-local (HIPAA `O6`).

Two image definitions live in this directory:

| Dockerfile | Package | Base | License / Visibility | When to use |
| --- | --- | --- | --- | --- |
| **`Dockerfile.universal`** *(recommended default)* | `ghcr.io/goliath-research/goliath-worker-universal` | `ubuntu:26.04` (`resolute`), multi-arch (`linux/amd64` + `linux/arm64`) | MIT (public or private GHCR) | Default for NVIDIA CUDA, AMD ROCm/HIP, and CPU/ARM64 nodes; pairs with `deploy/compose/` |
| `Dockerfile` *(optional legacy `-clara` flavor)* | `ghcr.io/goliath-research/goliath-worker` | `nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (`ubuntu:22.04` / `jammy`) | Parabricks EULA (**private GHCR only**) | Only when NVIDIA Clara `pbrun` is explicitly required |

---

## Universal image (`Dockerfile.universal`)

Multi-stage `ubuntu:26.04` build supporting `linux/amd64` and `linux/arm64`:

1. **`extractor-builder`** — Builds **`GoliathExtractor`** (originated from MethylDackel and substantially extended with QC statistics, coordinate mate clipping, Zstd HDF5, and direct HTSlib `--mod-bam` gDNA `4mC`/`5mC`/`6mA`/`5hmC` extraction) plus `libH5Zzstd.so` from source for `TARGETARCH`. Staged at `/opt/goliath-extractor/{bin,lib/hdf5_zstd_plugin}` so `auto_detect_hdf5_zstd_plugin()` finds the plugin with zero `HDF5_PLUGIN_PATH`. *(Note: never install `libcurl4-openssl-dev` alongside `libhts-dev` on Ubuntu 26.04; use `libcurl4-gnutls-dev`.)*
2. **`align-builder`** — Materializes **`GoliathAlign`**'s frozen `pixi` environment (`mojo 1.4`, `max 27.1`, `python 3.14`, `zstd`, `h5py`, `hdf5plugin`, `numpy`). `bin/goliath-align` auto-detects NVIDIA CUDA (`libmojo-compiler-nvptx-plugin`), AMD ROCm/HIP, or CPU targets.
3. **`runtime`** — Minimal `ubuntu:26.04` runtime with native `python3.14`, `gcc` + `libc6-dev` (so `bin/goliath-align` links AOT Mojo binaries against system `GLIBC_2.34+`), all tools from `scripts/system_tools.list`, isolated `/opt/awscli`, and `/start.sh` (`start-universal.sh`). `sshd` is **disabled by default** (`GOLIATH_WORKER_KEEPALIVE=0`).

### Build & smoke check

```bash
# Single-arch local build
docker build \
  -f deploy/workers/image/Dockerfile.universal \
  -t ghcr.io/goliath-research/goliath-worker-universal:dev \
  deploy/workers/image

# Verify GoliathExtractor (without HDF5_PLUGIN_PATH), Mojo 1.4, Python 3.14, and system tools
docker run --rm --entrypoint /start.sh \
  ghcr.io/goliath-research/goliath-worker-universal:dev --version-check

# Multi-arch buildx (linux/amd64 + linux/arm64)
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  -f deploy/workers/image/Dockerfile.universal \
  -t ghcr.io/goliath-research/goliath-worker-universal:dev \
  deploy/workers/image
```

Pass `--secret id=gh_token,env=GH_TOKEN` if building against private GitHub repositories.

---

## Legacy Clara Parabricks image (`Dockerfile`)

Provider-neutral GPU worker with **NVIDIA Clara Parabricks 4.7.0-1** on `PATH` (`pbrun`).

- **Base / licensing:** `FROM nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (Ubuntu 22.04). NGC API key required. **Keep GHCR private** (Parabricks EULA). RunPod needs `RUNPOD_REGISTRY_AUTH_ID` / `--registry-auth`.
- **Offline system-deps:** Release builds `ubuntu-22.04-amd64` offline apt repos (jammy + updates + security + deadsnakes `python3.14`).
- **GoliathAlign / Mojo:** `release-assemble` downloads `goliath-align-host-linux-amd64-resolute.tar.gz` into the deploy bundle; on boot `start_shared_worker.sh` → `goliath_align_local.sh` extracts it onto local disk and sets `GOLIATH_ALIGN_HOME`.
- **CI:** See `.github/workflows/goliath-worker-image.yml` (secret `NGC_API_KEY`).
