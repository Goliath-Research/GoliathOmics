# syntax=docker/dockerfile:1.7
# goliath-worker: canonical platform-agnostic multi-arch (linux/amd64, linux/arm64)
# Ubuntu 26.04 MIT-clean GoliathOmics worker image. This is the Mojo container.
# It is not Clara and it is not NVIDIA-only.
#
# Bundles:
#   - GoliathExtractor (goliath-extractor + auto-detected libH5Zzstd.so)
#   - GoliathAlign Mojo 1.4 / MAX 27.1 / Python 3.14, AOT-compiled at image build
#     for cpu, nvidia-sm_80, nvidia-sm_89, nvidia-sm_90, amdgpu-gfx942, and
#     amdgpu-gfx1150. Host code is pinned to a portable CPU (x86-64-v3 on
#     amd64, generic on arm64) so AOT binaries run on non-AVX-512 x86-64.
#   - GoliathOmics + GoliathApp Python worker venv (/opt/goliath-worker-venv:
#     goliath-worker, methyl-worker, methyl-extract, goliath-gateway,
#     goliath-workflow-run, goliath-cfg, all 26 packages/*, skops)
#   - Python 3.14 + system_tools.list + isolated awscli
#
# The runtime image does not ship pixi, the Mojo compiler, or gcc. Target Linux
# runs the prebuilt binaries and does not compile Mojo.
#
# The optional NVIDIA-only Clara Parabricks image is a separate local container:
#   deploy/workers/image/Dockerfile.clara  (local NVIDIA builds only; not published to GHCR)
#
# No NGC dependency, no nested Docker, no sshd by default (HIPAA O6 / O16).
#
# Build from repository root (native or buildx multi-arch):
#   docker buildx build \
#     --platform linux/amd64,linux/arm64 \
#     -f deploy/workers/image/Dockerfile \
#     -t ghcr.io/goliath-research/goliath-worker:latest \
#     .
#
# Optional private-repo auth during build:
#   --secret id=gh_token,env=GH_TOKEN

ARG UBUNTU_IMAGE=ubuntu:26.04

# ---------------------------------------------------------------------------
# Stage 1: Build GoliathExtractor + HDF5 Zstd filter plugin from source
# ---------------------------------------------------------------------------
FROM ${UBUNTU_IMAGE} AS extractor-builder

ARG DEBIAN_FRONTEND=noninteractive
ARG GOLIATH_EXTRACTOR_REPO=https://github.com/Goliath-Research/GoliathExtractor.git
ARG GOLIATH_EXTRACTOR_REF=d7ae83b985ee66dd7a5d60b2fcdd7b49c1ef1ccb

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# NOTE: Do NOT install libcurl4-openssl-dev here — on Ubuntu 26.04, libhts-dev
# depends on libcurl4-gnutls-dev and conflicts with the OpenSSL variant.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential \
      cmake \
      git \
      ca-certificates \
      pkg-config \
      libhdf5-dev \
      libhts-dev \
      zlib1g-dev \
      libbz2-dev \
      liblzma-dev \
      libcurl4-gnutls-dev \
      libssl-dev \
      libzstd-dev \
 && rm -rf /var/lib/apt/lists/*

RUN --mount=type=secret,id=gh_token,required=false \
    git_args=(); \
    if [[ -s /run/secrets/gh_token ]]; then \
      tok="$(cat /run/secrets/gh_token)"; \
      auth_b64="$(printf 'x-access-token:%s' "$tok" | base64 -w0)"; \
      git_args=(-c "http.https://github.com/.extraheader=AUTHORIZATION: basic ${auth_b64}"); \
    fi; \
    git init /src/GoliathExtractor; \
    git -C /src/GoliathExtractor remote add origin "${GOLIATH_EXTRACTOR_REPO}"; \
    git "${git_args[@]}" -C /src/GoliathExtractor fetch --depth 1 origin "${GOLIATH_EXTRACTOR_REF}"; \
    git -C /src/GoliathExtractor checkout --detach FETCH_HEAD

WORKDIR /src/GoliathExtractor

# Builds build/dynamic/<arch>/goliath-extractor and libH5Zzstd.so for TARGETARCH.
# Layout /opt/goliath-extractor/{bin,lib/hdf5_zstd_plugin} lets
# auto_detect_hdf5_zstd_plugin() resolve the plugin with zero HDF5_PLUGIN_PATH.
RUN make dynamic plugin \
 && bin_path="$(make -s print-dynamic-bin)" \
 && bin_dir="$(dirname "$bin_path")" \
 && install -d /out/opt/goliath-extractor/bin /out/opt/goliath-extractor/lib/hdf5_zstd_plugin \
 && install -m 0755 "$bin_path" /out/opt/goliath-extractor/bin/goliath-extractor \
 && install -m 0755 "${bin_dir}/hdf5_zstd_plugin/libH5Zzstd.so" \
      /out/opt/goliath-extractor/lib/hdf5_zstd_plugin/libH5Zzstd.so

# ---------------------------------------------------------------------------
# Stage 2: Materialize GoliathAlign and AOT-compile every Mojo entry point
# ---------------------------------------------------------------------------
FROM ${UBUNTU_IMAGE} AS align-builder

ARG DEBIAN_FRONTEND=noninteractive
ARG GOLIATH_ALIGN_REPO=https://github.com/Goliath-Research/GoliathAlign.git
ARG GOLIATH_ALIGN_REF=dd9e7aa9dd1495bf4f15f5e2debe19adad8ac141
ARG TARGETARCH
ARG PIXI_VERSION=0.87.0
ARG PIXI_SHA256_AMD64=8b101f60fcd7a3792e5788f92477f9e5d77ab7aa57f30ab25e244fbf7bac6aa7
ARG PIXI_SHA256_ARM64=d30d089b12d00802d01cb5c87a5a74b2259feee045b4fef75956249910c08f34

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
      bzip2 \
      tar \
      binutils \
      build-essential \
 && rm -rf /var/lib/apt/lists/*

# Download pinned pixi release tarball and verify SHA-256 checksum (no curl|sh).
RUN case "${TARGETARCH}" in \
      amd64) pixi_arch="x86_64-unknown-linux-musl"; pixi_sha="${PIXI_SHA256_AMD64}" ;; \
      arm64) pixi_arch="aarch64-unknown-linux-musl"; pixi_sha="${PIXI_SHA256_ARM64}" ;; \
      *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/pixi.tar.gz \
      "https://github.com/prefix-dev/pixi/releases/download/v${PIXI_VERSION}/pixi-${pixi_arch}.tar.gz" \
 && echo "${pixi_sha}  /tmp/pixi.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/pixi.tar.gz -C /usr/local/bin pixi \
 && chmod 0755 /usr/local/bin/pixi \
 && rm -f /tmp/pixi.tar.gz \
 && /usr/local/bin/pixi --version

RUN --mount=type=secret,id=gh_token,required=false \
    git_args=(); \
    if [[ -s /run/secrets/gh_token ]]; then \
      tok="$(cat /run/secrets/gh_token)"; \
      auth_b64="$(printf 'x-access-token:%s' "$tok" | base64 -w0)"; \
      git_args=(-c "http.https://github.com/.extraheader=AUTHORIZATION: basic ${auth_b64}"); \
    fi; \
    git init /opt/goliath-align; \
    git -C /opt/goliath-align remote add origin "${GOLIATH_ALIGN_REPO}"; \
    git "${git_args[@]}" -C /opt/goliath-align fetch --depth 1 origin "${GOLIATH_ALIGN_REF}"; \
    git -C /opt/goliath-align checkout --detach FETCH_HEAD

WORKDIR /opt/goliath-align

COPY deploy/workers/image/prebuilt/build_mojo_aot.sh deploy/workers/image/prebuilt/stage_runtime.sh \
  deploy/workers/image/prebuilt/configure_runtime_env.sh /tmp/prebuilt/
RUN chmod 0755 /tmp/prebuilt/build_mojo_aot.sh /tmp/prebuilt/stage_runtime.sh \
 && /usr/local/bin/pixi install --frozen \
 && /tmp/prebuilt/build_mojo_aot.sh /opt/goliath-align /opt/goliath-align/libexec/aot \
 && /tmp/prebuilt/stage_runtime.sh /opt/goliath-align /out/opt/goliath-align \
 && rm -rf /root/.cache/rattler /root/.cache/pixi /opt/goliath-align/.git

# ---------------------------------------------------------------------------
# Stage 3: Build GoliathOmics + GoliathApp Python 3.14 worker venv
# ---------------------------------------------------------------------------
FROM ${UBUNTU_IMAGE} AS omics-builder

ARG DEBIAN_FRONTEND=noninteractive
ARG GOLIATH_APP_REPO=https://github.com/Goliath-Research/GoliathApp.git
ARG GOLIATH_APP_REF=18a43a747fbc09dd2477173afe67c10dbd03c73c
ARG GOLIATH_OMICS_VERSION=1.0.0

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential \
      git \
      ca-certificates \
      pkg-config \
      python3 \
      python3.14 \
      python3.14-venv \
      python3.14-dev \
      libhts-dev \
      libhdf5-dev \
      libzstd-dev \
      zlib1g-dev \
      libbz2-dev \
      liblzma-dev \
      libcurl4-gnutls-dev \
      libssl-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src/GoliathOmics
COPY requirements-pipeline.txt ./
COPY scripts/packages.list scripts/build_gateway_wheel.sh scripts/fix_wheel_path_deps.py scripts/detect_platform.sh scripts/check_gateway_wheel.sh scripts/
COPY src/ src/
COPY packages/ packages/
COPY domain/ domain/
COPY workflow_engine/ workflow_engine/
COPY workers/ workers/

RUN --mount=type=secret,id=gh_token,required=false \
    set -euo pipefail; \
    if [[ -s /run/secrets/gh_token ]]; then \
      tok="$(cat /run/secrets/gh_token)"; \
      auth_b64="$(printf 'x-access-token:%s' "$tok" | base64 -w0)"; \
      export GIT_CONFIG_COUNT=1 \
             GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" \
             GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${auth_b64}"; \
    fi; \
    python3.14 -m venv /opt/goliath-worker-venv; \
    /opt/goliath-worker-venv/bin/pip install --no-cache-dir -U pip build wheel setuptools poetry-core; \
    sed -i 's/\r$//' /src/GoliathOmics/scripts/*.sh /src/GoliathOmics/scripts/packages.list; \
    mkdir -p /tmp/wheels; \
    while IFS= read -r line || [[ -n "$line" ]]; do \
      line="${line%%#*}"; \
      line="$(printf '%s' "$line" | tr -d '\r' | xargs)"; \
      [[ -z "$line" ]] && continue; \
      if [[ "$line" == "workflow_engine" ]]; then \
        echo "[omics-builder] wheel: workflow_engine (goliath-gateway)"; \
        GOLIATH_APP_URL="${GOLIATH_APP_REPO}" \
        GOLIATH_APP_REF="${GOLIATH_APP_REF}" \
        PYTHON_BIN=/opt/goliath-worker-venv/bin/python \
        PATH="/opt/goliath-worker-venv/bin:${PATH}" \
        bash scripts/build_gateway_wheel.sh --version "${GOLIATH_OMICS_VERSION}" --wheels /tmp/wheels; \
        continue; \
      fi; \
      if [[ -d "/src/GoliathOmics/packages/${line}" ]]; then \
        pkg_path="/src/GoliathOmics/packages/${line}"; \
      elif [[ -d "/src/GoliathOmics/${line}" ]]; then \
        pkg_path="/src/GoliathOmics/${line}"; \
      else \
        echo "[omics-builder] ERROR: package not found for ${line}" >&2; \
        exit 1; \
      fi; \
      echo "[omics-builder] wheel: ${line}"; \
      /opt/goliath-worker-venv/bin/pip wheel "$pkg_path" -w /tmp/wheels --no-deps --no-build-isolation; \
    done < /src/GoliathOmics/scripts/packages.list; \
    /opt/goliath-worker-venv/bin/python /src/GoliathOmics/scripts/fix_wheel_path_deps.py /tmp/wheels; \
    PATH="/opt/goliath-worker-venv/bin:${PATH}" bash /src/GoliathOmics/scripts/check_gateway_wheel.sh /tmp/wheels; \
    /opt/goliath-worker-venv/bin/pip install --no-cache-dir \
      --find-links /tmp/wheels \
      -r /src/GoliathOmics/requirements-pipeline.txt \
      skops \
      /tmp/wheels/*.whl; \
    /opt/goliath-worker-venv/bin/python -c "import methyl_worker, goliath_omics, goliath_worker, h5py, hdf5plugin, pysam, skops, pydantic, cryptography, boto3; print('omics venv imports ok')"; \
    test -x /opt/goliath-worker-venv/bin/goliath-worker; \
    test -x /opt/goliath-worker-venv/bin/methyl-worker; \
    rm -rf /tmp/wheels /src/GoliathOmics

# ---------------------------------------------------------------------------
# Stage 4: Minimal Ubuntu 26.04 runtime image (no compiler, no pixi, no Clara)
# ---------------------------------------------------------------------------
FROM ${UBUNTU_IMAGE} AS runtime

ARG DEBIAN_FRONTEND=noninteractive
ARG TARGETARCH

LABEL org.opencontainers.image.title="goliath-worker" \
      org.opencontainers.image.description="Platform-agnostic GoliathOmics worker with prebuilt GoliathAlign Mojo binaries and full GoliathOmics Python venv (not Clara, not NVIDIA-only)" \
      org.opencontainers.image.source="https://github.com/Goliath-Research/GoliathOmics" \
      org.opencontainers.image.licenses="MIT"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Ubuntu 26.04 (resolute) ships python3.14, libhts3t64, libhdf5-310, libhdf5-hl-310,
# libzstd1, samtools, bedtools, fastp, pigz, and acl natively.
# gcc / pixi / the Mojo compiler stay in the builder. Runtime executes AOT binaries.
# openssh-server is only started when GOLIATH_WORKER_KEEPALIVE=1 (RunPod compatibility).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      tini \
      openssh-server \
      samtools \
      bedtools \
      fastp \
      pigz \
      gzip \
      acl \
      tar \
      coreutils \
      python3 \
      python3.14 \
      python3.14-venv \
      libhts3t64 \
      libhdf5-310 \
      libhdf5-hl-310 \
      libzstd1 \
      libcurl3t64-gnutls \
      zlib1g \
      libdeflate0 \
      libbz2-1.0 \
      liblzma5 \
 && ln -sf /usr/bin/python3.14 /usr/local/bin/python3 \
 && ln -sf /usr/bin/python3.14 /usr/local/bin/python \
 && mkdir -p /var/run/sshd /run/sshd \
 && ssh-keygen -A \
 && rm -rf /var/lib/apt/lists/*

# Isolated aws CLI venv for S3-compatible object stores (never touches worker pins).
RUN python3.14 -m venv /opt/awscli \
 && /opt/awscli/bin/pip install --no-cache-dir "awscli>=1.36,<2" \
 && ln -sf /opt/awscli/bin/aws /usr/local/bin/aws \
 && aws --version

# GoliathExtractor + auto-detected HDF5 Zstd plugin (no HDF5_PLUGIN_PATH required).
COPY --from=extractor-builder /out/opt/goliath-extractor /opt/goliath-extractor
RUN ln -sf /opt/goliath-extractor/bin/goliath-extractor /usr/local/bin/goliath-extractor \
 && ln -sf /opt/goliath-extractor/bin/goliath-extractor /usr/local/bin/MethylExtractor \
 && install -d /usr/local/hdf5/lib/plugin \
 && cp /opt/goliath-extractor/lib/hdf5_zstd_plugin/libH5Zzstd.so /usr/local/hdf5/lib/plugin/libH5Zzstd.so

# Prebuilt GoliathAlign tree + Mojo runtime libraries. No pixi, no compiler.
COPY --from=align-builder /out/opt/goliath-align /opt/goliath-align
COPY deploy/workers/image/prebuilt/goliath-align /opt/goliath-align/bin/goliath-align
COPY deploy/workers/image/prebuilt/mojo /usr/local/bin/mojo
COPY deploy/workers/image/prebuilt/select_aot_target.sh /opt/goliath-align/libexec/select_aot_target.sh
COPY deploy/workers/image/prebuilt/configure_runtime_env.sh /opt/goliath-align/libexec/configure_runtime_env.sh
RUN printf '%s\n' '#!/usr/bin/env bash' \
      'set -euo pipefail' \
      'SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"' \
      'exec "$SCRIPT_DIR/goliath-align" "$@"' \
      >/opt/goliath-align/bin/methylGrapher \
 && chmod 0755 /opt/goliath-align/bin/goliath-align \
      /opt/goliath-align/bin/methylGrapher \
      /usr/local/bin/mojo \
      /opt/goliath-align/libexec/select_aot_target.sh \
      /opt/goliath-align/libexec/configure_runtime_env.sh \
 && ln -sf /opt/goliath-align/bin/goliath-align /usr/local/bin/goliath-align \
 && ln -sf /opt/goliath-align/bin/goliath-align /usr/local/bin/methylGrapher \
 && test -x /opt/goliath-align/libexec/aot/cpu/cli \
 && test -x /opt/goliath-align/libexec/aot/cpu/linear_mapper \
 && test -x /opt/goliath-align/libexec/aot/nvidia-sm_80/cli \
 && test -x /opt/goliath-align/libexec/aot/nvidia-sm_89/cli \
 && test -x /opt/goliath-align/libexec/aot/nvidia-sm_90/cli \
 && test -x /opt/goliath-align/libexec/aot/amdgpu-gfx942/cli \
 && test -x /opt/goliath-align/libexec/aot/amdgpu-gfx1150/cli \
 && ! command -v pixi \
 && ! command -v gcc

# Full GoliathOmics + GoliathApp Python worker venv (goliath-worker, methyl-worker, etc.).
COPY --from=omics-builder /opt/goliath-worker-venv /opt/goliath-worker-venv
RUN for bin in goliath-worker methyl-worker methyl-extract goliath-gateway goliath-workflow-run goliath-cfg; do \
      if [[ -x "/opt/goliath-worker-venv/bin/${bin}" ]]; then \
        ln -sf "/opt/goliath-worker-venv/bin/${bin}" "/usr/local/bin/${bin}"; \
      fi; \
    done

COPY deploy/workers/image/start.sh /start.sh
RUN groupadd --gid 10001 goliath \
 && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash goliath \
 && chmod 0755 /start.sh \
 && mkdir -p /tmp/methyl-pb /work \
      /opt/goliath-align/mojo-runtime/share/max/cache \
      /opt/goliath-align/mojo-runtime/share/max/crashdb \
 && chown -R goliath:goliath /tmp/methyl-pb /work \
      /opt/goliath-align/mojo-runtime/share/max/cache \
      /opt/goliath-align/mojo-runtime/share/max/crashdb

ENV GOLIATH_START_KEEPALIVE=/start.sh \
    GOLIATH_WORKER_KEEPALIVE=0 \
    GOLIATH_WORKER_VENV=/opt/goliath-worker-venv \
    GOLIATH_ALIGN_HOME=/opt/goliath-align \
    GOLIATH_ALIGN_BIN=/usr/local/bin/goliath-align \
    GOLIATH_EXTRACTOR_BIN=/usr/local/bin/goliath-extractor \
    METHYL_METHYLGRAPHER_MODE=host \
    METHYLGRAPHER_ENGINE=mojo \
    METHYL_LOCAL_TMP=/tmp/methyl-pb \
    PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/opt/goliath-align/mojo-runtime/lib \
    MODULAR_HOME=/opt/goliath-align/mojo-runtime/share/max \
    PATH="/opt/goliath-worker-venv/bin:/opt/goliath-extractor/bin:/opt/goliath-align/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

USER goliath

HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
  CMD test -x /usr/local/bin/goliath-worker && test -x /usr/local/bin/goliath-extractor && test -x /usr/local/bin/goliath-align && test -d "${METHYL_LOCAL_TMP:-/tmp/methyl-pb}"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/start.sh"]
