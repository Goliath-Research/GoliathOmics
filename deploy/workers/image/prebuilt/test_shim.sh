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
cp "${HERE}/configure_runtime_env.sh" "${GOLIATH_ALIGN_HOME}/libexec/configure_runtime_env.sh"
chmod 0755 "${GOLIATH_ALIGN_HOME}/libexec/select_aot_target.sh" \
  "${GOLIATH_ALIGN_HOME}/libexec/configure_runtime_env.sh"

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

PATH_BEFORE_GPU_STUB="${PATH}"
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
GOLIATH_ALIGN="${HERE}/goliath-align"
chmod 0755 "$MOJO" "$GOLIATH_ALIGN" "${HERE}/select_aot_target.sh" "${HERE}/configure_runtime_env.sh"

# --- UTF-8 / POSIX locale self-configuration (no caller-supplied LANG / PYTHONUTF8) ---
clean_utf8_env=(
  env -u LANG -u LC_ALL -u LC_CTYPE -u PYTHONUTF8 -u PYTHONIOENCODING
  LC_ALL=C LANG= PYTHONUTF8=
)
loc="$("${clean_utf8_env[@]}" bash -lc "
  source '${GOLIATH_ALIGN_HOME}/libexec/configure_runtime_env.sh'
  configure_utf8_locale_if_needed
  if [[ -n \"\${LC_ALL:-}\" ]]; then
    charmap=\$(locale charmap 2>/dev/null || true)
    u=\${charmap^^}
    case \"\$u\" in
      UTF-8|UTF8) printf '%s' \"\$LC_ALL\"; exit 0 ;;
    esac
  fi
  if [[ \"\${PYTHONUTF8:-}\" == '1' ]]; then
    printf 'utf8-mode'
    exit 0
  fi
  exit 1
")"
[[ -n "$loc" ]] || fail "configure_utf8_locale_if_needed under LC_ALL=C"

utf8_out="$("${clean_utf8_env[@]}" bash -lc "
  source '${GOLIATH_ALIGN_HOME}/libexec/configure_runtime_env.sh'
  configure_utf8_locale_if_needed
  python3 -c '
import subprocess, sys
proc = subprocess.run(
    [sys.executable, \"-c\", \"print(\\\"linear_mapper → ok ≈\\\")\"],
    capture_output=True,
    text=True,
    check=True,
)
sys.stdout.write(proc.stdout)
'
")"
[[ "$utf8_out" == *"linear_mapper → ok ≈"* ]] || fail "UTF-8 subprocess under LC_ALL=C after configure: $utf8_out"

out="$("${clean_utf8_env[@]}" env GOLIATH_ALIGN_HOME="${GOLIATH_ALIGN_HOME}" \
  PATH="${PATH_BEFORE_GPU_STUB}" "$GOLIATH_ALIGN" help)"
[[ "$out" == "ran cpu/cli help" ]] || fail "goliath-align AOT launcher under LC_ALL=C: $out"

preserved="$(
  LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 PYTHONUTF8=1 bash -lc '
    source "'"${GOLIATH_ALIGN_HOME}/libexec/configure_runtime_env.sh"'"
    configure_utf8_locale_if_needed
    printf "%s:%s" "${LC_ALL:-}" "${PYTHONUTF8:-}"
  ')"
[[ "$preserved" == "en_US.UTF-8:1" ]] || fail "should preserve caller UTF-8 locale: $preserved"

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
