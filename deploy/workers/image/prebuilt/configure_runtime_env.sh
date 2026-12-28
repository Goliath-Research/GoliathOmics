# shellcheck shell=bash
# Prebuilt GoliathAlign runtime helpers (source only; not executed directly).
# Self-configure UTF-8 locale and Python text mode when the caller left LC_* / LANG
# unset or on legacy C/POSIX, so embedded Python can decode UTF-8 child output (→, ≈).
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  echo "configure_runtime_env.sh must be sourced" >&2
  exit 1
fi

configure_utf8_locale_if_needed() {
  # Honor explicit operator pin (e.g. LC_ALL=C sort pipelines still set only when needed).
  if [[ -n "${GOLIATH_ALIGN_FORCE_LOCALE:-}" ]]; then
    return 0
  fi

  local need_locale=0
  local charmap=""
  if charmap="$(locale charmap 2>/dev/null || true)"; then
  :; else
    need_locale=1
  fi

  if [[ "$need_locale" == 0 ]]; then
    case "${charmap^^}" in
      UTF-8|UTF8|ASCII|US-ASCII|646|ISO-646*)
        ;;
      *)
        need_locale=1
        ;;
    esac
  fi

  local need_pyutf8=0
  if [[ -z "${PYTHONUTF8:-}" ]]; then
    need_pyutf8=1
  fi

  if [[ "$need_locale" == 0 && "$need_pyutf8" == 0 ]]; then
    return 0
  fi

  if [[ "$need_locale" == 1 ]]; then
  local pick=""
  local loc
  if command -v locale >/dev/null 2>&1; then
    while IFS= read -r loc; do
      loc="${loc%$'\r'}"
      [[ -n "$loc" ]] || continue
      case "${loc,,}" in
        c.utf-8|c.utf8) pick="$loc"; break ;;
      esac
    done < <(locale -a 2>/dev/null || true)
    if [[ -z "$pick" ]]; then
      while IFS= read -r loc; do
        loc="${loc%$'\r'}"
        [[ -n "$loc" ]] || continue
        if [[ "${loc,,}" == *utf* ]]; then
          pick="$loc"
          break
        fi
      done < <(locale -a 2>/dev/null || true)
    fi
  fi
  if [[ -n "$pick" ]]; then
    export LANG="$pick"
    export LC_ALL="$pick"
  else
    # No UTF-8 locale in image: rely on Python UTF-8 mode for text I/O.
    need_pyutf8=1
  fi
  fi

  if [[ "$need_pyutf8" == 1 ]]; then
    export PYTHONUTF8=1
  fi

  if [[ -z "${PYTHONIOENCODING:-}" ]]; then
    export PYTHONIOENCODING=utf-8
  fi
}

setup_mojo_runtime_libs() {
  local root="${1:?}"
  if [[ -d "${root}/mojo-runtime/lib" ]]; then
    export LD_LIBRARY_PATH="${root}/mojo-runtime/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
  if [[ -d "${root}/mojo-runtime" ]]; then
    export PYTHONHOME="${PYTHONHOME:-${root}/mojo-runtime}"
    export PATH="${root}/mojo-runtime/bin:${PATH}"
  fi
  if [[ -d "${root}/mojo-runtime/share/max" ]]; then
    export MODULAR_HOME="${MODULAR_HOME:-${root}/mojo-runtime/share/max}"
  fi
  export MODULAR_CACHE_DIR="${MODULAR_CACHE_DIR:-/tmp/modular_cache}"
  mkdir -p "${MODULAR_CACHE_DIR}" 2>/dev/null || true
  local libpy
  for libpy in "${root}/mojo-runtime/lib"/libpython3.*.so.1.0; do
    if [[ -e "$libpy" ]]; then
      export LD_PRELOAD="${libpy}${LD_PRELOAD:+:$LD_PRELOAD}"
      break
    fi
  done
}

setup_modular_nvptx_compiler() {
  local root="${1:-}"
  if [[ -n "${MODULAR_NVPTX_COMPILER_PATH:-}" ]]; then
    return 0
  fi
  local ptx
  for ptx in \
    "${root:+"${root}/cuda/bin/ptxas"}" \
    /usr/local/cuda/bin/ptxas \
    /usr/lib/cuda/bin/ptxas \
    /usr/bin/ptxas
  do
    if [[ -n "$ptx" && -x "$ptx" ]]; then
      export MODULAR_NVPTX_COMPILER_PATH="$ptx"
      return 0
    fi
  done
}