"""O4 — Recursive worker output closure, no stdout_tail, enum reject_reason, code-only errors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from methyl_worker.collectors import GenericPipelineCollector, ManifestFirstCollector
from methyl_worker.sample_archive import ALLOWED_SAMPLE_REJECT_REASONS, validate_reject_reason
from methyl_worker.task_models.base import ActionOutputBase

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = REPO_ROOT / "schemas" / "actions" / "catalog.json"
_PLATFORM_NAMESPACES = frozenset({"core", "engine", "inv", "platform"})


def _walk_schema_for_closure(
    node: Any,
    path: str,
    defs: dict[str, Any],
    issues: list[str],
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    if not isinstance(node, dict):
        return
    if "$ref" in node:
        ref = str(node["$ref"])
        if ref in seen_refs:
            return
        if ref.startswith("#/$defs/"):
            target = defs.get(ref.split("/")[-1])
            if target is None:
                issues.append(f"{path}: unresolved ref {ref}")
            else:
                _walk_schema_for_closure(target, path, defs, issues, seen_refs | {ref})
        else:
            issues.append(f"{path}: non-local ref {ref}")
        return
    for comb in ("anyOf", "oneOf", "allOf"):
        if comb in node:
            for idx, sub in enumerate(node[comb]):
                if sub == {"type": "null"}:
                    continue
                _walk_schema_for_closure(sub, f"{path}.{comb}[{idx}]", defs, issues, seen_refs)
            return
    node_type = node.get("type")
    if node_type is None:
        if "enum" not in node and "const" not in node:
            issues.append(f"{path}: untyped schema node (no type/enum/const)")
        return
    if node_type == "string":
        if not any(k in node for k in ("maxLength", "enum", "const", "pattern", "format")):
            issues.append(f"{path}: unbounded string")
    elif node_type == "object":
        if node.get("additionalProperties") is not False:
            issues.append(
                f"{path}: open object (additionalProperties={node.get('additionalProperties')!r})"
            )
        for prop_name, prop_schema in (node.get("properties") or {}).items():
            if prop_name == "stdout_tail":
                issues.append(f"{path}.{prop_name}: forbidden stdout_tail field")
            _walk_schema_for_closure(prop_schema, f"{path}.{prop_name}", defs, issues, seen_refs)
    elif node_type == "array":
        items = node.get("items")
        if items is None:
            issues.append(f"{path}: untyped array items")
        else:
            _walk_schema_for_closure(items, f"{path}[]", defs, issues, seen_refs)


def test_every_omics_output_schema_is_recursively_closed_and_bounded() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    actions = catalog.get("actions") or {}
    checked = 0
    all_issues: list[str] = []
    for action_name, spec in sorted(actions.items()):
        if not isinstance(spec, dict) or spec.get("namespace") in _PLATFORM_NAMESPACES:
            continue
        out_schema = ((spec.get("schemas") or {}).get("output") or {}).get("schema_json")
        assert isinstance(out_schema, dict), f"missing output schema_json for {action_name}"
        checked += 1
        issues: list[str] = []
        _walk_schema_for_closure(out_schema, "", out_schema.get("$defs") or {}, issues)
        for iss in issues:
            all_issues.append(f"{action_name}{iss}")
    assert checked > 0
    assert all_issues == [], "Output closure violations:\n" + "\n".join(all_issues)


def test_stdout_identifier_never_leaks_into_collected_output() -> None:
    planted = "SYNTHETIC-PATIENT-NAME-99887766"
    assert "stdout_tail" not in ActionOutputBase.model_fields

    generic = GenericPipelineCollector().collect({}, action_name="pipeline.test", stdout=planted)
    assert planted not in json.dumps(generic)
    assert "stdout_tail" not in generic

    mf = ManifestFirstCollector(
        output_model=ActionOutputBase,
        resolve_output_dir=lambda _: None,
    ).collect({}, action_name="pipeline.test", stdout=planted)
    assert planted not in json.dumps(mf)
    assert "stdout_tail" not in mf


def test_sample_archive_reject_reason_enum_only() -> None:
    assert validate_reject_reason(None) is None
    for code in sorted(ALLOWED_SAMPLE_REJECT_REASONS):
        assert validate_reject_reason(code) == code

    with pytest.raises(ValueError, match="allowed reason code"):
        validate_reject_reason("Patient Jane Doe failed QC due to sample swap")
