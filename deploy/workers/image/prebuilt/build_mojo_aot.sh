#!/usr/bin/env bash
# AOT-compile every GoliathAlign Mojo entry point used at runtime.
# Invoked only during the image build. The runtime image ships these
# binaries and must not compile Mojo again.
#
# Pin a portable host CPU so GitHub Actions builders with AVX-512 do not
# emit illegal instructions for older x86-64 hosts (for example AMD EPYC
# 7763 / Zen 3). Override with GOLIATH_MOJO_HOST_CPU when needed.
set -euo pipefail

ROOT="${1:-/opt/goliath-align}"
OUT="${2:-${ROOT}/libexec/aot}"
PIXI_BIN="${PIXI_BIN:-/usr/local/bin/pixi}"

cd "$ROOT"
mkdir -p "$OUT"

if [[ ! -x "$PIXI_BIN" ]]; then
  echo "pixi is required in the builder to compile Mojo" >&2
  exit 1
fi

host_arch="$(uname -m)"
case "$host_arch" in
  x86_64|amd64)
    HOST_CPU="${GOLIATH_MOJO_HOST_CPU:-x86-64-v3}"
    ;;
  aarch64|arm64)
    HOST_CPU="${GOLIATH_MOJO_HOST_CPU:-generic}"
    ;;
  *)
    echo "unsupported host architecture for Mojo AOT: ${host_arch}" >&2
    exit 1
    ;;
esac

echo "[aot] host arch ${host_arch}; Mojo --target-cpu ${HOST_CPU}"

mojo_build() {
  local dest="$1"
  shift
  mkdir -p "$(dirname "$dest")"
  echo "[aot] mojo build --target-cpu ${HOST_CPU} $* -> $dest"
  "$PIXI_BIN" run mojo build --target-cpu "$HOST_CPU" "$@" -o "$dest"
  test -x "$dest"
}

# Fail the image build if amd64 AOT output still contains AVX-512.
# zmm registers are the clean objdump signal for EVEX / 512-bit code.
verify_no_avx512() {
  local bin="$1"
  local hits
  if [[ "$host_arch" != "x86_64" && "$host_arch" != "amd64" ]]; then
    return 0
  fi
  if ! command -v objdump >/dev/null 2>&1; then
    echo "objdump is required to verify amd64 AOT binaries have no AVX-512" >&2
    exit 1
  fi
  hits="$(objdump -d "$bin" | grep -E 'zmm[0-9]+' || true)"
  if [[ -n "$hits" ]]; then
    echo "AVX-512 leaked into ${bin} (compiled for host CPU ${HOST_CPU}):" >&2
    printf '%s\n' "$hits" | head -n 8 >&2
    exit 1
  fi
}

# CPU / host plus the GPU targets GoliathAlign CI already compiles.
# Runtime selects the matching binary; it never invokes the compiler.
TARGETS=(
  "cpu|"
  "nvidia-sm_80|--target-accelerator nvidia:sm_80"
  "nvidia-sm_89|--target-accelerator nvidia:sm_89"
  "nvidia-sm_90|--target-accelerator nvidia:sm_90"
  "amdgpu-gfx942|--target-accelerator amdgpu:gfx942"
  "amdgpu-gfx1150|--target-accelerator amdgpu:gfx1150"
)

CLI_I=(
  -I cli
  -I gpu-common/src
  -I fq2bam-meth/src
  -I giraffe/src
  -I longread/src
  -I methylgrapher/src
  -I numeric/src
)
LINEAR_I=(
  -I gpu-common/src
  -I fq2bam-meth/src
  -I giraffe/src
  -I methylgrapher/src
)
LONGREAD_I=(
  -I gpu-common/src
  -I longread/src
)

for spec in "${TARGETS[@]}"; do
  name="${spec%%|*}"
  accel="${spec#*|}"
  accel_args=()
  if [[ -n "$accel" ]]; then
    # shellcheck disable=SC2206
    accel_args=($accel)
  fi
  dest_dir="${OUT}/${name}"
  mojo_build "${dest_dir}/cli" "${accel_args[@]}" "${CLI_I[@]}" cli/main.mojo
  mojo_build "${dest_dir}/linear_mapper" "${accel_args[@]}" "${LINEAR_I[@]}" \
    fq2bam-meth/src/linear_mapper.mojo
  mojo_build "${dest_dir}/longread_mapper" "${accel_args[@]}" "${LONGREAD_I[@]}" \
    longread/src/longread_mapper.mojo
  mojo_build "${dest_dir}/motif_engine" "${accel_args[@]}" "${LONGREAD_I[@]}" \
    longread/src/motif_engine.mojo
done

while IFS= read -r -d '' bin; do
  verify_no_avx512 "$bin"
done < <(find "$OUT" -type f -executable -print0)

"$PIXI_BIN" run mojo --version >"${OUT}/MOJO_VERSION.txt"
printf '%s\n' "$HOST_CPU" >"${OUT}/MOJO_HOST_CPU.txt"
if git -C "$ROOT" rev-parse HEAD >/dev/null 2>&1; then
  git -C "$ROOT" rev-parse HEAD >"${OUT}/GOLIATH_ALIGN_SHA.txt"
fi
find "$OUT" -type f -name '*' | LC_ALL=C sort
echo "[aot] compiled $(find "$OUT" -type f -executable | wc -l) binaries"
echo "[aot] verified portable host ISA (${HOST_CPU})"
