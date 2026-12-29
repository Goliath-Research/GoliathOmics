# goliath-worker container images

SamplePrep aligners, extractors, and the `GoliathOmics` Python worker run as **host binaries inside the worker container** — no nested Docker, keeping BAM scratch strictly worker-local (HIPAA `O6`).

GoliathOmics publishes a single public GHCR container package: `ghcr.io/goliath-research/goliath-worker` (the prebuilt Mojo + GoliathOmics venv image). Anonymous `docker pull` is allowed. Only authorized personnel can push. Public visibility is set in GitHub Packages settings.

Two Dockerfiles live in this directory. Clara Parabricks is NVIDIA-only, so the canonical Mojo worker is a different container. `Dockerfile.clara` is for local NVIDIA builds only and is not published to GHCR.

| Dockerfile | Image | Base | License / Visibility | When to use |
| --- | --- | --- | --- | --- |
| **`Dockerfile`** *(canonical Mojo worker)* | `ghcr.io/goliath-research/goliath-worker` | `ubuntu:26.04` (`resolute`), multi-arch (`linux/amd64` + `linux/arm64`) | MIT (**public GHCR**; anonymous pull; authorized personnel push) | Default platform-agnostic worker: CPU, NVIDIA CUDA, and AMD ROCm/HIP. Bundles prebuilt AOT GoliathAlign Mojo + GoliathExtractor + full GoliathOmics Python venv. Pairs with `deploy/compose/` |
| `Dockerfile.clara` *(optional local Clara worker)* | local tag only (for example `goliath-worker-clara:local`) | `nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (`ubuntu:22.04` / `jammy`) | Parabricks EULA (**local NVIDIA builds only**; not published to GHCR) | **NVIDIA-only.** Use only when Clara `pbrun` is required (or run NVIDIA's NGC image directly) |

The Clara image does not contain the Mojo worker, and the Mojo image does not contain Clara.

---

## Canonical Mojo image (`Dockerfile`)

Four-stage `ubuntu:26.04` build supporting `linux/amd64` and `linux/arm64`:

1. **`extractor-builder`** — Builds **`GoliathExtractor`** plus `libH5Zzstd.so` from source for `TARGETARCH`. Staged at `/opt/goliath-extractor/{bin,lib/hdf5_zstd_plugin}` so `auto_detect_hdf5_zstd_plugin()` finds the plugin with zero `HDF5_PLUGIN_PATH`. *(Never install `libcurl4-openssl-dev` alongside `libhts-dev` on Ubuntu 26.04; use `libcurl4-gnutls-dev`.)*
2. **`align-builder`** — Checks out GoliathAlign `dd9e7aa9dd1495bf4f15f5e2debe19adad8ac141`, installs the frozen `pixi` environment (`mojo 1.4`, `max 27.1`, `python 3.14`), and AOT-compiles `cli/main.mojo`, `linear_mapper.mojo`, `longread_mapper.mojo`, and `motif_engine.mojo` for host, `sm_80`, `sm_89`, `sm_90`, `gfx942`, and `gfx1150`. Host code is compiled with Mojo `--target-cpu x86-64-v3` on `linux/amd64` (AVX2 + FMA + BMI2, no AVX-512) and `--target-cpu generic` on `linux/arm64`, overridable with `GOLIATH_MOJO_HOST_CPU`. The builder then fails if `objdump -d` finds `zmm` / AVX-512 registers in any amd64 AOT binary.
3. **`omics-builder`** — Builds every first-party wheel from `scripts/packages.list` (including `goliath-gateway` from `GoliathApp`, `goliath-omics`, and `methyl-worker` providing both `goliath-worker` and `methyl-worker`) plus `requirements-pipeline.txt` and `skops` into `/opt/goliath-worker-venv`.
4. **`runtime`** — Minimal `ubuntu:26.04` runtime (`UID 10001` non-root `goliath`) with prebuilt Mojo binaries, Mojo runtime libraries, `libdeflate0` (for pure-Mojo parallel `libdeflate` BGZF compression with `zlib` fallback), full `GoliathOmics` Python worker venv, native `python3.14`, all tools from `scripts/system_tools.list`, isolated `/opt/awscli`, and `/start.sh`. `pixi`, the Mojo compiler, `gcc`, and `pbrun` are all absent. `sshd` is **disabled by default** (`GOLIATH_WORKER_KEEPALIVE=0`). The `goliath-align` / `mojo` launchers source `libexec/configure_runtime_env.sh` to pick a UTF-8 locale (or enable Python UTF-8 mode) when the container starts with POSIX `C`/`LANG=` — no `ENV LANG=…` Dockerfile workaround.

CI workflow: `.github/workflows/goliath-worker-image.yml`. Pull requests build and smoke without pushing. Pushes to `main` publish multi-arch `ghcr.io/goliath-research/goliath-worker` (`2026.12.27`, `sha-<short>`, and `latest`) with CycloneDX SBOM artifacts. That package is the single public GHCR container package for GoliathOmics. Anonymous `docker pull` is allowed. Only authorized personnel can push. Public visibility is set in GitHub Packages settings; the workflow does not change package visibility.

### Pull and run

`ghcr.io/goliath-research/goliath-worker` is a public package. Anonymous `docker pull` is allowed.

```bash
docker pull ghcr.io/goliath-research/goliath-worker:latest

docker run --rm --entrypoint /start.sh \
  ghcr.io/goliath-research/goliath-worker:latest --version-check

# NVIDIA CUDA
docker run --rm --gpus all \
  ghcr.io/goliath-research/goliath-worker:latest goliath-align help

# AMD ROCm/HIP
docker run --rm --device /dev/kfd --device /dev/dri \
  ghcr.io/goliath-research/goliath-worker:latest goliath-align help

# CPU
docker run --rm \
  ghcr.io/goliath-research/goliath-worker:latest goliath-align help
```

### Local build & smoke check (from repository root)

```bash
docker build \
  -f deploy/workers/image/Dockerfile \
  -t ghcr.io/goliath-research/goliath-worker:dev \
  .

docker run --rm --entrypoint /start.sh \
  ghcr.io/goliath-research/goliath-worker:dev --version-check
```

Pass `--secret id=gh_token,env=GH_TOKEN` if building against private GitHub repositories.

---

## Optional Clara Parabricks image (`Dockerfile.clara`) — NVIDIA-only, local builds

- **Base / licensing:** `FROM nvcr.io/nvidia/clara/clara-parabricks:4.7.0-1` (Ubuntu 22.04). Requires `NGC_API_KEY`. Parabricks EULA forbids public redistribution of Clara. This Dockerfile is for local NVIDIA builds only and is not published to GHCR.
- **CI:** GoliathOmics does not publish a Clara image. The only GHCR worker package is public `ghcr.io/goliath-research/goliath-worker`.

```bash
echo "$NGC_API_KEY" | docker login nvcr.io -u '$oauthtoken' --password-stdin

docker build \
  -f deploy/workers/image/Dockerfile.clara \
  -t goliath-worker-clara:local \
  .

docker run --rm --gpus all --entrypoint /start.sh \
  goliath-worker-clara:local --version-check
```
