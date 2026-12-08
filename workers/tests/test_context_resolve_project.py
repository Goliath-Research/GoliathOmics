"""Tests for context.resolve_project in-process handler."""

from __future__ import annotations

import sys
from pathlib import Path

from local_project_support import project_with_local_samples

_WORKERS = Path(__file__).resolve().parents[1]
if str(_WORKERS) not in sys.path:
    sys.path.insert(0, str(_WORKERS))

from methyl_worker import handlers
from methyl_worker.depends import call_in_process_handler
from methyl_worker.task_models.context_models import ResolveProjectTaskInput
from methyl_worker.task_models.runtime_models import TaskRuntimeContext


def test_handle_context_resolve_project_smoke(tmp_path: Path) -> None:
    project_path = (
        Path(__file__).resolve().parents[2]
        / "workflow_engine"
        / "domain"
        / "checks"
        / "buffy_healthy_vs_pca"
        / "configs"
        / "project_Buffy_healthy_vs_PCa.json"
    )
    if not project_path.is_file():
        import pytest

        pytest.skip(f"smoke project missing: {project_path}")

    local = project_with_local_samples(project_path, tmp_path)
    out = call_in_process_handler(
        handlers._handle_context_resolve_project,
        "context.resolve-project",
        "context.resolve_project",
        ResolveProjectTaskInput(tool="ContextResolveProject", projectPath=str(local)),
        TaskRuntimeContext(),
    )
    wire = out.model_dump(mode="json")["resolvedProject"]
    assert wire["$type"] == "ResolvedProject"
    assert wire["comparisons"]


def _closed_violations(node, defs, path, seen=()):
    """Walk an output JSON Schema, following $ref; report open objects and unbounded strings."""
    out = []
    ref = node.get("$ref")
    if ref:
        name = ref.rsplit("/", 1)[-1]
        if name in seen:
            return out
        return _closed_violations(defs[name], defs, path, seen + (name,))
    for branch in node.get("anyOf", []) + node.get("allOf", []) + node.get("oneOf", []):
        out += _closed_violations(branch, defs, path, seen)
    types = node.get("type")
    types = set(types) if isinstance(types, list) else {types}
    if "object" in types or "properties" in node:
        if node.get("additionalProperties") is not False:
            out.append(f"{path}: object is not closed (additionalProperties must be false)")
        for name, sub in (node.get("properties") or {}).items():
            out += _closed_violations(sub, defs, f"{path}.{name}", seen)
    if "array" in types and isinstance(node.get("items"), dict):
        out += _closed_violations(node["items"], defs, f"{path}[]", seen)
    if "string" in types and not any(k in node for k in ("enum", "const", "pattern", "maxLength", "format")):
        out.append(f"{path}: string is unbounded")
    return out


def test_resolved_project_output_schema_is_closed_and_typed() -> None:
    """The action policy check does not follow $ref, so walk the definitions here (nothing open)."""
    from methyl_worker.task_models.context_models import ResolveProjectTaskOutput

    schema = ResolveProjectTaskOutput.model_json_schema(mode="serialization")
    defs = schema.get("$defs", {})
    node = schema["properties"]["resolvedProject"]
    assert node.get("$ref"), "resolvedProject must be a typed model, not an open dict"
    assert _closed_violations(node, defs, "resolvedProject") == []


def test_resolved_project_output_keeps_wire_format_and_rejects_unknown_fields() -> None:
    import pytest
    from pydantic import ValidationError

    from methyl_worker.task_models.context_models import ResolveProjectTaskOutput

    tagged = {
        "$type": "ResolvedProject",
        "projectPath": "/work/p/project.json",
        "groups": [
            {
                "$type": "MethylGroup",
                "label": "ctl",
                "role": "control",
                "count": 1,
                "projectPath": "/work/p/project.json",
                "sampleRefs": [{"$type": "MethylSampleRef", "sampleId": "S1", "sampleDir": "/work/samples/S1"}],
            }
        ],
        "comparisons": [
            {
                "$type": "ResolvedComparison",
                "label": "dis",
                "controlGroup": "ctl",
                "diseaseGroup": "dis",
                "comparisonLabel": "dis",
                "centroid1Dir": "/work/c1",
                "centroid2Dir": "/work/c2",
                "detectOutDir": "/work/d",
                "mapperOutDir": "/work/m",
                "enricherOutDir": "/work/e",
                "classifierOutDir": "/work/k",
                "controlSamplePaths": ["/work/samples/S1"],
                "diseaseSamplePaths": ["/work/samples/S2"],
            }
        ],
        "chromosomes": ["chr1"],
        "contexts": ["CG"],
        "centroid1Dir": "/work/c1",
        "centroidSeedGroups": [
            {"$type": "CentroidSeedGroup", "label": "ctl", "addSamples": ["/work/samples/S1"], "removeSamples": [], "centroidDir": "/work/seed"}
        ],
    }
    out = ResolveProjectTaskOutput(status="ok", resolvedProject=tagged)
    assert out.model_dump(mode="json")["resolvedProject"] == tagged
    assert list(out.model_dump(mode="json")["resolvedProject"])[0] == "$type"
    bad = {**tagged, "surprise": 1}
    with pytest.raises(ValidationError):
        ResolveProjectTaskOutput(status="ok", resolvedProject=bad)


def test_resolved_project_output_accepts_what_the_producer_emits() -> None:
    """Round-trip real ``build_resolved_project`` output (every field it sets must be representable)."""
    import pytest
    from methyl_domain.types import ResolvedComparison, ResolvedProject, to_tagged_json
    from methyl_domain.types import CentroidSeedGroup, MethylGroup, MethylSampleRef

    from methyl_worker.task_models.context_models import ResolveProjectTaskOutput

    rp = ResolvedProject(
        projectPath="/work/p/project.json",
        groups=[
            MethylGroup(
                label="ctl",
                role="control",
                sampleRefs=[MethylSampleRef(sampleId="S1", sampleDir="/work/samples/S1")],
                count=1,
                projectPath="/work/p/project.json",
            )
        ],
        comparisons=[
            ResolvedComparison(
                label="dis", controlGroup="ctl", diseaseGroup="dis", comparisonLabel="dis",
                centroid1Dir="/c1", centroid2Dir="/c2", detectOutDir="/d", mapperOutDir="/m",
                enricherOutDir="/e", classifierOutDir="/k",
                controlSamplePaths=["/s1"], diseaseSamplePaths=["/s2"],
            )
        ],
        chromosomes=["chr1"],
        centroid1Dir="/c1",
        centroidSeedGroups=[CentroidSeedGroup(label="ctl", addSamples=["/s1"], centroidDir="/seed")],
    )
    tagged = to_tagged_json(rp)
    out = ResolveProjectTaskOutput(status="ok", resolvedProject=tagged)
    assert out.model_dump(mode="json")["resolvedProject"] == tagged
