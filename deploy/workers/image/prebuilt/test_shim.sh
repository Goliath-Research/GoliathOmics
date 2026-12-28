#!/usr/bin/env bash
# Host-side tests for the prebuilt Mojo runtime overlay. Does not compile Mojo.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

export GOLIATH_ALIGN_HOME="${TMP}/align"
mkdir -p "${GOLIATH_ALIGN_HOME}/libexec/aot/cpu" \
  "${GOLIATH_ALIGN_HOME}/libexec/aot/nvidia-sm_80" \
  "${GOLIATH_ALIGN_HOME}/libexec/aot/nvidia-sm_89" \
  "${GOLIATH_ALIGN_HOME}/libexec/aot/nvidia-sm_90" \
  "${GOLIATH_ALIGN_HOME}/libexec/aot/amdgpu-gfx942" \
  "${GOLIATH_ALIGN_HOME}/libexec/aot/amdgpu-gfx1150" \
  "${GOLIATH_ALIGN_HOME}/mojo-runtime/lib" \
  "${GOLIATH_ALIGN_HOME}/mojo-runtime/share/max"

cp "${HERE}/select_aot_target.sh" "${GOLIATH_ALIGN_HOME}/libexec/select_aot_target.sh"
chmod 0755 "${GOLIATH_ALIGN_HOME}/libexec/select_aot_target.sh"

for target in cpu nvidia-sm_80 nvidia-sm_89 nvidia-sm_90 amdgpu-gfx942 amdgpu-gfx1150; do
  for prog in cli linear_mapper longread_mapper motif_engine; do
    cat >"${GOLIATH_ALIGN_HOME}/libexec/aot/${target}/${prog}" <<EOF
#!/usr/bin/env bash
echo "ran ${target}/${prog} \$*"
EOF
    chmod 0755 "${GOLIATH_ALIGN_HOME}/libexec/aot/${target}/${prog}"
  done
done
printf '%s\n' "Mojo 1.4.0 test" >"${GOLIATH_ALIGN_HOME}/libexec/aot/MOJO_VERSION.txt"

SELECT="${GOLIATH_ALIGN_HOME}/libexec/select_aot_target.sh"
[[ "$("$SELECT")" == "cpu" ]] || fail "default target should be cpu"
[[ "$("$SELECT" --target-accelerator sm_90)" == "nvidia-sm_90" ]] || fail "sm_90"
[[ "$("$SELECT" --target-accelerator nvidia:sm_80)" == "nvidia-sm_80" ]] || fail "nvidia:sm_80"
[[ "$("$SELECT" --target-accelerator sm_89)" == "nvidia-sm_89" ]] || fail "sm_89"
[[ "$("$SELECT" --target-accelerator nvidia:sm_89)" == "nvidia-sm_89" ]] || fail "nvidia:sm_89"
[[ "$("$SELECT" --target-accelerator 89)" == "nvidia-sm_89" ]] || fail "89 maps to sm_89"
[[ "$("$SELECT" --target-accelerator amdgpu:gfx942)" == "amdgpu-gfx942" ]] || fail "gfx942"
[[ "$("$SELECT" --target-accelerator gfx1150)" == "amdgpu-gfx1150" ]] || fail "gfx1150"
GOLIATH_ALIGN_AOT_TARGET=sm_86
export GOLIATH_ALIGN_AOT_TARGET
[[ "$("$SELECT")" == "nvidia-sm_80" ]] || fail "sm_86 maps to sm_80"
unset GOLIATH_ALIGN_AOT_TARGET
GOLIATH_ALIGN_AOT_TARGET=sm_89
export GOLIATH_ALIGN_AOT_TARGET
[[ "$("$SELECT")" == "nvidia-sm_89" ]] || fail "sm_89 maps to nvidia-sm_89"
unset GOLIATH_ALIGN_AOT_TARGET

mkdir -p "${TMP}/bin"
cat >"${TMP}/bin/nvidia-smi" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *"--query-gpu=compute_cap"* ]]; then
  printf '%s\n' "8.9"
  exit 0
fi
exit 1
EOF
chmod 0755 "${TMP}/bin/nvidia-smi"
PATH="${TMP}/bin:${PATH}"
[[ "$("$SELECT")" == "nvidia-sm_89" ]] || fail "compute_cap 8.9 maps to nvidia-sm_89"

MOJO="${HERE}/mojo"
chmod 0755 "$MOJO" "${HERE}/goliath-align" "${HERE}/select_aot_target.sh"

ver="$("$MOJO" --version)"
[[ "$ver" == "Mojo 1.4.0 test" ]] || fail "mojo --version: $ver"

out="$("$MOJO" run --target-accelerator sm_90 -I cli cli/main.mojo help)"
[[ "$out" == "ran nvidia-sm_90/cli help" ]] || fail "mojo run cli: $out"

out="$("$MOJO" run --target-accelerator sm_89 -I cli cli/main.mojo help)"
[[ "$out" == "ran nvidia-sm_89/cli help" ]] || fail "mojo run sm_89 cli: $out"

built="${TMP}/linear_mapper_cached"
"$MOJO" build --target-accelerator amdgpu:gfx1150 -I fq2bam-meth/src \
  fq2bam-meth/src/linear_mapper.mojo -o "$built"
[[ -x "$built" ]] || fail "mojo build did not write $built"
ran="$("$built" -in reads.fq)"
[[ "$ran" == "ran amdgpu-gfx1150/linear_mapper -in reads.fq" ]] || fail "wrapper run: $ran"

if "$MOJO" compile cli/main.mojo >/dev/null 2>&1; then
  fail "shim must refuse compile"
fi

echo "prebuilt mojo shim tests ok"
