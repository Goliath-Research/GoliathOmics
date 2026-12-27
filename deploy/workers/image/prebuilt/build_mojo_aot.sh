#!/usr/bin/env bash
# AOT-compile every GoliathAlign Mojo entry point used at runtime.
# Invoked only during the image build. The runtime image ships these
# binaries and must not compile Mojo again.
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

mojo_build() {
  local dest="$1"
  shift
  mkdir -p "$(dirname "$dest")"
  echo "[aot] mojo build $* -> $dest"
  "$PIXI_BIN" run mojo build "$@" -o "$dest"
  test -x "$dest"
}

# CPU / host plus the GPU targets GoliathAlign CI already compiles.
# Runtime selects the matching binary; it never invokes the compiler.
TARGETS=(
  "cpu|"
  "nvidia-sm_80|--target-accelerator nvidia:sm_80"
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

"$PIXI_BIN" run mojo --version >"${OUT}/MOJO_VERSION.txt"
if git -C "$ROOT" rev-parse HEAD >/dev/null 2>&1; then
  git -C "$ROOT" rev-parse HEAD >"${OUT}/GOLIATH_ALIGN_SHA.txt"
fi
find "$OUT" -type f -name '*' | LC_ALL=C sort
echo "[aot] compiled $(find "$OUT" -type f -executable | wc -l) binaries"
