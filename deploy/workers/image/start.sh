#!/usr/bin/env bash
# Entrypoint for canonical goliath-worker (Ubuntu 26.04, multi-arch, prebuilt Mojo + GoliathOmics venv).
#
# Modes:
#   --version-check              Verify zero Clara (pbrun), GoliathExtractor (unset HDF5_PLUGIN_PATH),
#                                prebuilt GoliathAlign Mojo binaries, GoliathOmics Python worker venv,
#                                Python 3.14, and system_tools.list. pixi, the Mojo compiler, and gcc
#                                must be absent.
#   GOLIATH_WORKER_KEEPALIVE=0   (Default, Compose/on-prem/HIPAA O16) NEVER starts sshd.
#   GOLIATH_WORKER_KEEPALIVE=1   (RunPod compatibility) installs PUBLIC_KEY, starts sshd,
#                                and execs sleep infinity.
set -euo pipefail

if [[ "${1:-}" == "--version-check" ]]; then
  echo "[version-check] Verifying zero NVIDIA Clara Parabricks contamination:"
  if command -v pbrun >/dev/null 2>&1; then
    echo "[version-check] ERROR: pbrun must not exist in canonical Mojo goliath-worker image" >&2
    exit 1
  fi
  echo "  pbrun absent ok"

  echo "[version-check] GoliathExtractor (unsetting HDF5_PLUGIN_PATH to confirm auto-detection):"
  env -u HDF5_PLUGIN_PATH goliath-extractor --help >/dev/null
  test -f /opt/goliath-extractor/lib/hdf5_zstd_plugin/libH5Zzstd.so
  echo "  goliath-extractor ok (libH5Zzstd.so staged for auto-detection)"

  echo "[version-check] GoliathAlign prebuilt Mojo:"
  test -x /usr/local/bin/goliath-align
  test -x /usr/local/bin/mojo
  home="${GOLIATH_ALIGN_HOME:-/opt/goliath-align}"
  test -x "${home}/libexec/aot/cpu/cli"
  test -x "${home}/libexec/aot/cpu/linear_mapper"
  test -x "${home}/libexec/aot/cpu/longread_mapper"
  test -x "${home}/libexec/aot/cpu/motif_engine"
  mojo --version
  goliath-align help >/dev/null
  if command -v pixi >/dev/null 2>&1; then
    echo "[version-check] ERROR: pixi must not be installed in the runtime image" >&2
    exit 1
  fi
  if command -v gcc >/dev/null 2>&1 || command -v cc >/dev/null 2>&1; then
    echo "[version-check] ERROR: a C compiler must not be installed in the runtime image" >&2
    exit 1
  fi
  if [[ -x "${home}/mojo-runtime/bin/mojo" ]]; then
    echo "[version-check] ERROR: Mojo compiler leaked into the runtime tree" >&2
    exit 1
  fi

  echo "[version-check] GoliathOmics Python worker venv:"
  test -x /usr/local/bin/goliath-worker
  test -x /usr/local/bin/methyl-worker
  "${GOLIATH_WORKER_VENV:-/opt/goliath-worker-venv}/bin/python" -c \
    "import methyl_worker, goliath_omics, goliath_worker, h5py, hdf5plugin, pysam, skops, pydantic, cryptography, boto3; print('  worker venv imports ok')"

  echo "[version-check] Python & system_tools.list:"
  python3.14 --version
  for t in samtools bedtools fastp pigz gzip setfacl curl tar python3 python3.14 sha256sum aws; do
    command -v "$t" >/dev/null || { echo "[version-check] ERROR: missing tool '$t'" >&2; exit 1; }
  done
  echo "[version-check] ok"
  exit 0
fi

# Ensure worker-local scratch exists and never resolves onto /work (HIPAA O6).
work_mount="${GOLIATH_WORK_MOUNT:-/work}"
local_tmp="${METHYL_LOCAL_TMP:-/tmp/methyl-pb}"
mkdir -p "$local_tmp"
work_real="$(realpath -m "$work_mount")"
tmp_real="$(realpath -m "$local_tmp")"
if [[ "$tmp_real" == "$work_real" || "$tmp_real" == "${work_real}/"* ]]; then
  echo "[goliath-worker] ERROR: METHYL_LOCAL_TMP ($tmp_real) must not reside on shared mount ($work_real) (HIPAA O6)." >&2
  exit 1
fi
export METHYL_LOCAL_TMP="$tmp_real"

if [[ -n "${GOLIATH_ALIGN_HOME:-}" && -d "${GOLIATH_ALIGN_HOME}/bin" ]]; then
  export PATH="${GOLIATH_ALIGN_HOME}/bin:${PATH}"
fi

# Optional RunPod keepalive mode (opt-in only; disabled by default).
if [[ "${GOLIATH_WORKER_KEEPALIVE:-0}" == "1" ]]; then
  mkdir -p /var/run/sshd /run/sshd
  if [[ -n "${PUBLIC_KEY:-}" ]]; then
    install -d -m 700 /root/.ssh
    touch /root/.ssh/authorized_keys
    chmod 600 /root/.ssh/authorized_keys
    while IFS= read -r key; do
      key="${key%$'\r'}"
      [[ -n "$key" ]] || continue
      grep -qxF -- "$key" /root/.ssh/authorized_keys || printf '%s\n' "$key" >>/root/.ssh/authorized_keys
    done <<<"$PUBLIC_KEY"
  fi
  if ! pgrep -x sshd >/dev/null 2>&1; then
    /usr/sbin/sshd || true
  fi
  printf '[goliath-worker] keepalive mode: sshd on :22 (no Jupyter in this image)\n' >&2
  exec sleep infinity
fi

# Strict default mode (Compose / on-prem): never start sshd.
if [[ -n "${GOLIATH_WORKER_CMD:-}" ]]; then
  exec bash -lc "$GOLIATH_WORKER_CMD"
fi

if [[ -f "${work_mount}/goliath/current" ]]; then
  rel_dir="$(tr -d '\r\n' <"${work_mount}/goliath/current")"
  if [[ -n "$rel_dir" && -x "${rel_dir}/scripts/start_shared_worker.sh" ]]; then
    exec "${rel_dir}/scripts/start_shared_worker.sh"
  fi
fi

if command -v goliath-worker >/dev/null 2>&1; then
  exec goliath-worker
fi

if command -v methyl-worker >/dev/null 2>&1; then
  exec methyl-worker
fi

cat >&2 <<'EOF'
[goliath-worker] Ready (sshd disabled). No worker command was found.
Provide one of:
  - GOLIATH_WORKER_CMD="<command>"
  - A promoted release at /work/goliath/current (scripts/start_shared_worker.sh)
  - goliath-worker on PATH
EOF
exit 1
