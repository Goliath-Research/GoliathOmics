#!/usr/bin/env bash
# Copy the GoliathAlign tree plus Mojo runtime libraries into /out.
# Drops pixi, the Mojo compiler, and the linker so the runtime image cannot
# compile Mojo.
set -euo pipefail

SRC="${1:-/opt/goliath-align}"
DEST="${2:-/out/opt/goliath-align}"
PIXI_ENV="${SRC}/.pixi/envs/default"

[[ -d "$SRC" ]] || { echo "missing $SRC" >&2; exit 1; }
[[ -d "$PIXI_ENV" ]] || { echo "missing pixi env $PIXI_ENV" >&2; exit 1; }
[[ -d "${SRC}/libexec/aot" ]] || { echo "missing AOT binaries" >&2; exit 1; }

rm -rf "$DEST"
mkdir -p "$DEST" "${DEST}/mojo-runtime/bin" "${DEST}/mojo-runtime/lib/mojo" \
  "${DEST}/mojo-runtime/share/max" "${DEST}/bin" "${DEST}/libexec"

# Source + Python orchestration stay in the image; execution uses AOT binaries.
for item in cli gpu-common fq2bam-meth giraffe longread methylgrapher numeric pod5 \
            pixi.toml pixi.lock mojoproject.toml LICENSE README.md; do
  if [[ -e "${SRC}/${item}" ]]; then
    cp -a "${SRC}/${item}" "${DEST}/"
  fi
done
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cp -a "${SRC}/libexec/." "${DEST}/libexec/"
if [[ -f "${SCRIPT_DIR}/configure_runtime_env.sh" ]]; then
  cp -a "${SCRIPT_DIR}/configure_runtime_env.sh" "${DEST}/libexec/configure_runtime_env.sh"
  chmod 0755 "${DEST}/libexec/configure_runtime_env.sh"
fi

PY_VER=""
if [[ -x "${PIXI_ENV}/bin/python3" ]]; then
  PY_VER="$("${PIXI_ENV}/bin/python3" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  cp -a "${PIXI_ENV}/bin/python3" "${DEST}/mojo-runtime/bin/"
  for py in "python${PY_VER}" python; do
    [[ -e "${PIXI_ENV}/bin/$py" ]] && cp -a "${PIXI_ENV}/bin/$py" "${DEST}/mojo-runtime/bin/" || true
  done
fi

if [[ -d "${PIXI_ENV}/lib/mojo" ]]; then
  cp -a "${PIXI_ENV}/lib/mojo/." "${DEST}/mojo-runtime/lib/mojo/"
fi

for lib in \
  libMSupportGlobals.so libAsyncRTRuntimeGlobals.so libAsyncRTMojoBindings.so \
  libNVPTX.so libKGENCompilerRTShared.so libMGPRT.so \
  libmax.so libmax_profiler_shim.so libmax_sys_internal_shim.so \
  libstdc++.so.6 libgcc_s.so.1 \
  libpython3.so ${PY_VER:+"libpython${PY_VER}.so" "libpython${PY_VER}.so.1.0"}
do
  [[ -e "${PIXI_ENV}/lib/$lib" ]] && cp -a "${PIXI_ENV}/lib/$lib" "${DEST}/mojo-runtime/lib/" || true
done

if [[ -n "$PY_VER" && -d "${PIXI_ENV}/lib/python${PY_VER}" ]]; then
  mkdir -p "${DEST}/mojo-runtime/lib/python${PY_VER}"
  cp -a "${PIXI_ENV}/lib/python${PY_VER}/." "${DEST}/mojo-runtime/lib/python${PY_VER}/"
fi

# Keep remaining shared libraries the AOT binaries may load, without compiler tools.
if [[ -d "${PIXI_ENV}/lib" ]]; then
  find "${PIXI_ENV}/lib" -maxdepth 1 -type f \( -name '*.so' -o -name '*.so.*' \) \
    -exec cp -a {} "${DEST}/mojo-runtime/lib/" \;
fi

if [[ -f "${PIXI_ENV}/share/max/modular.cfg" ]]; then
  sed -e "s|${PIXI_ENV}|${DEST}/mojo-runtime|g" \
    "${PIXI_ENV}/share/max/modular.cfg" >"${DEST}/mojo-runtime/share/max/modular.cfg"
fi
mkdir -p "${DEST}/mojo-runtime/share/max/crashdb" "${DEST}/mojo-runtime/share/max/cache"
chmod -R a+rwX "${DEST}/mojo-runtime/share/max" || true

# Compiler / package manager must not ship in the runtime tree.
# lib/mojo is the runtime library directory, not the compiler.
rm -f "${DEST}/mojo-runtime/bin/mojo" "${DEST}/mojo-runtime/bin/lld" \
  "${DEST}/mojo-runtime/bin/pixi"
if [[ -e "${DEST}/mojo-runtime/bin/mojo" || -e "${DEST}/mojo-runtime/bin/pixi" ]]; then
  echo "compiler or pixi leaked into runtime tree" >&2
  exit 1
fi
if find "$DEST" -type f \( -name mojo -o -name pixi \) | grep -q .; then
  echo "compiler or pixi leaked into runtime tree:" >&2
  find "$DEST" -type f \( -name mojo -o -name pixi \) >&2
  exit 1
fi

test -x "${DEST}/libexec/aot/cpu/cli"
test -x "${DEST}/libexec/aot/cpu/linear_mapper"
test -x "${DEST}/libexec/aot/nvidia-sm_89/cli"
echo "[stage] runtime tree ready at $DEST"
