"""Verify all exported action output schemas satisfy GoliathApp W17 closure policy without Omics exemptions."""

from __future__ import annotations

import json
from pathlib import Path

from goliath_app.actions.output_schema_policy import (
    check_catalog_output_policy,
    validate_output_schema_policy,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO_ROOT / "schemas" / "actions" / "catalog.json"
_PLATFORM_NAMESPACES = frozenset({"core", "engine", "inv", "platform"})


def test_exported_action_catalog_passes_w17_output_policy() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    assert list(check_catalog_output_policy(catalog)) == []


def test_omics_action_outputs_require_no_exemptions() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    omics_actions = {
        name: spec
        for name, spec in (catalog.get("actions") or {}).items()
        if isinstance(spec, dict) and spec.get("namespace") not in _PLATFORM_NAMESPACES
    }
    assert omics_actions
    assert validate_output_schema_policy({"actions": omics_actions}, exemptions_doc={}) == []
