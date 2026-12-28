# goliath-worker container images

SamplePrep aligners and extractors run as **host binaries inside the worker container** — no nested Docker, keeping BAM scratch strictly worker-local (HIPAA `O6`).

Two separate images live in this directory. Clara Parabricks is NVIDIA-only, so the Mojo worker is a different container.

| Dockerfile | Package | Base | License / Visibility | When to use |
| --- | --- | --- | --- | --- |
| **`Dockerfile.universal`** *(Mojo worker, recommended default)* | `ghcr.io/goliath-research/goliath-worker-universal` | `ubuntu:26.04` (`resolute`), multi-arch (`linux/amd64` + `linux/arm64`) | MIT (public GHCR is allowed) | Platform-agnostic nodes: NVIDIA CUDA, AMD ROCm/HIP, and CPU/ARM64. Contains GoliathAlign Mojo already built. Pairs with `deploy/compose/` |
| `Dockerfile` *(Clara worker)* | `ghcr.io/goliath-research/goliath-worker` | `nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (`ubuntu:22.04` / `jammy`) | Parabricks EULA (**private GHCR only**) | **NVIDIA-only.** Use only when Clara `pbrun` is required |

The Clara image does not contain the Mojo worker, and the Mojo image does not contain Clara.

---

## Mojo image (`Dockerfile.universal`)

Multi-stage `ubuntu:26.04` build supporting `linux/amd64` and `linux/arm64`:

1. **`extractor-builder`** — Builds **`GoliathExtractor`** plus `libH5Zzstd.so` from source for `TARGETARCH`. Staged at `/opt/goliath-extractor/{bin,lib/hdf5_zstd_plugin}` so `auto_detect_hdf5_zstd_plugin()` finds the plugin with zero `HDF5_PLUGIN_PATH`. *(Note: never install `libcurl4-openssl-dev` alongside `libhts-dev` on Ubuntu 26.04; use `libcurl4-gnutls-dev`.)*
2. **`align-builder`** — Checks out GoliathAlign `249c2ff5dbc539b4fdcefbd212d3b29091b71189`, installs the frozen `pixi` environment (`mojo 1.4`, `max 27.1`, `python 3.14`), and AOT-compiles `cli/main.mojo`, `linear_mapper.mojo`, `longread_mapper.mojo`, and `motif_engine.mojo` for host, `sm_80`, `sm_90`, `gfx942`, and `gfx1150`.
3. **`runtime`** — Minimal `ubuntu:26.04` runtime with the prebuilt binaries, Mojo runtime libraries, Python orchestration, native `python3.14`, all tools from `scripts/system_tools.list`, isolated `/opt/awscli`, and `/start.sh` (`start-universal.sh`). pixi, the Mojo compiler, and gcc are omitted. `sshd` is **disabled by default** (`GOLIATH_WORKER_KEEPALIVE=0`).

Target Linux pulls this image and runs it. The host does not install the Mojo compiler, pixi, or supporting compile packages, and the container does not compile Mojo at start or at first alignment.

Default release tag after merge to `main`: `2026.12.27` (also `latest`). CI workflow: `.github/workflows/goliath-worker-universal-image.yml`. Pull requests build and smoke the image and do not push it. After a successful `main` publish, the workflow sets the GHCR package public.

### Pull and run

```bash
docker pull ghcr.io/goliath-research/goliath-worker-universal:2026.12.27

docker run --rm --entrypoint /start.sh \
  ghcr.io/goliath-research/goliath-worker-universal:2026.12.27 --version-check

# NVIDIA CUDA
docker run --rm --gpus all \
  ghcr.io/goliath-research/goliath-worker-universal:2026.12.27 \
  goliath-align help

# AMD ROCm/HIP
docker run --rm --device /dev/kfd --device /dev/dri \
  ghcr.io/goliath-research/goliath-worker-universal:2026.12.27 \
  goliath-align help

# CPU
docker run --rm \
  ghcr.io/goliath-research/goliath-worker-universal:2026.12.27 \
  goliath-align help
```

### Local build & smoke check

```bash
# Single-arch local build
docker build \
  -f deploy/workers/image/Dockerfile.universal \
  -t ghcr.io/goliath-research/goliath-worker-universal:dev \
  deploy/workers/image

# Verify extractor, prebuilt Mojo, Python 3.14, and that pixi/gcc are absent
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

## Clara Parabricks image (`Dockerfile`) — NVIDIA-only

Provider-neutral naming, NVIDIA-only runtime: **NVIDIA Clara Parabricks 4.7.0-1** on `PATH` (`pbrun`).

- **Base / licensing:** `FROM nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (Ubuntu 22.04). NGC API key required. **Keep GHCR private** (Parabricks EULA). Do not publish a Clara-derived image publicly. RunPod needs `RUNPOD_REGISTRY_AUTH_ID` / `--registry-auth`.
- **Offline system-deps:** Release builds `ubuntu-22.04-amd64` offline apt repos (jammy + updates + security + deadsnakes `python3.14`).
- **GoliathAlign / Mojo:** this Clara image does not bake the Mojo worker. `release-assemble` downloads `goliath-align-host-linux-amd64-resolute.tar.gz` into the deploy bundle; on boot `start_shared_worker.sh` → `goliath_align_local.sh` extracts it onto local disk and sets `GOLIATH_ALIGN_HOME`. Prefer `goliath-worker-universal` when the job is GoliathAlign rather than Clara `pbrun`.
- **CI:** See `.github/workflows/goliath-worker-image.yml` (secret `NGC_API_KEY`). Published tag remains `4.7.0-4`.
