#!/usr/bin/env bash
# Entrypoint for optional NVIDIA-only goliath-worker-clara (Clara Parabricks, private GHCR only).
set -euo pipefail

if [[ "${1:-}" == "--version-check" ]]; then
  command -v pbrun >/dev/null
  pbrun version
  command -v python3.14 >/dev/null
  python3.14 --version
  exit 0
fi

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

printf '[goliath-worker-clara] keepalive: sshd on :22 (no Jupyter in this image)\n' >&2
exec sleep infinity
