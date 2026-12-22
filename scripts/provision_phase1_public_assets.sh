#!/usr/bin/env bash
# Thin wrapper: Phase I provisioning is configured by JSON and CLI flags.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -x /opt/omics-venv/bin/python ]]; then
  PY=/opt/omics-venv/bin/python
else
  PY=python3
fi
exec "$PY" "${SCRIPT_DIR}/provision_phase1_public_assets.py" "$@"
