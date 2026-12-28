#!/usr/bin/env bash
# Print the prebuilt Mojo target directory name for this process.
# Used by the runtime launcher and the mojo shim. Never compiles.
set -euo pipefail

explicit="${GOLIATH_ALIGN_AOT_TARGET:-}"
cli_accel=""
prev=""
for tok in "$@"; do
  case "$prev" in
    --target-accelerator|--target_accelerator|-target_accelerator)
      cli_accel="$tok"
      prev=""
      continue
      ;;
  esac
  case "$tok" in
    --target-accelerator=*|--target_accelerator=*|-target_accelerator=*)
      cli_accel="${tok#*=}"
      ;;
    --target-accelerator|--target_accelerator|-target-accelerator)
      prev="$tok"
      ;;
  esac
done

raw="${cli_accel:-${explicit:-${METHYLGRAPHER_TARGET_ACCELERATOR:-}}}"
raw="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')"

normalize() {
  local v="$1"
  v="${v#nvidia:}"
  v="${v#amdgpu:}"
  case "$v" in
    ""|cpu|host) printf '%s\n' cpu ;;
    sm_80|sm_86|sm_87|80|86|87|nvidia:sm_80) printf '%s\n' nvidia-sm_80 ;;
    sm_89|89|nvidia:sm_89) printf '%s\n' nvidia-sm_89 ;;
    sm_90|sm_100|sm_101|sm_120|90|100|101|120|nvidia:sm_90) printf '%s\n' nvidia-sm_90 ;;
    gfx942|gfx90a) printf '%s\n' amdgpu-gfx942 ;;
    gfx1150|gfx1100|gfx1101|gfx1102) printf '%s\n' amdgpu-gfx1150 ;;
    *)
      if [[ "$v" == sm_* ]]; then
        local n="${v#sm_}"
        if [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 90 )); then
          printf '%s\n' nvidia-sm_90
        elif [[ "$n" =~ ^[0-9]+$ ]] && (( n == 89 )); then
          printf '%s\n' nvidia-sm_89
        else
          printf '%s\n' nvidia-sm_80
        fi
      elif [[ "$v" == gfx* ]]; then
        printf '%s\n' amdgpu-gfx942
      else
        printf '%s\n' cpu
      fi
      ;;
  esac
}

if [[ -n "$raw" ]]; then
  normalize "$raw"
  exit 0
fi

if command -v nvidia-smi >/dev/null 2>&1; then
  cc="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n1 | tr -d '[:space:].')"
  if [[ -n "$cc" ]]; then
    normalize "sm_${cc}"
    exit 0
  fi
fi

if command -v rocminfo >/dev/null 2>&1; then
  gfx="$(rocminfo 2>/dev/null | awk '/Name:[[:space:]]*gfx/{print $2; exit}')"
  if [[ -n "$gfx" ]]; then
    normalize "$gfx"
    exit 0
  fi
fi

printf '%s\n' cpu
