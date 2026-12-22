"""Omics-owned pipeline profile loader (paired GoliathApp D6 decoupling)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
DOMAIN = REPO / "workflow_engine" / "domain"
SCHEMAS_CONFIG = REPO / "schemas" / "config"
sys.path.insert(0, str(DOMAIN))

from pipeline_profiles import (  # noqa: E402
    load_procedure,
    load_profile,
    seed_pipeline_scope_flags,
    validate_procedure_analyte,
)


def test_load_samd_research_profile_has_modes_dir() -> None:
    profile = load_profile("samd_research")
    assert profile.get("pipelineProfile") == "samd_research"


def test_seed_pipeline_scope_flags_wgbs_pangenome() -> None:
    ctx = seed_pipeline_scope_flags(
        {"alignmentMode": "pangenome_wgbs", "actionConfig": {}},
        action_config={},
    )
    assert ctx.get("useWgbsPangenome") is True
    assert ctx.get("usePangenome") is True


def _load_json(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8")))


def test_load_bacterial_ont_procedure_and_scope_flags() -> None:
    proc = load_procedure("bacterial_ont_linear_motif")
    assert proc.get("pipelineProcedure") == "bacterial_ont_linear_motif"
    assert proc.get("libraryProtocol") == "nanopore_native"
    envelope_proc = load_procedure("bacterial_ont_natural_envelope")
    assert envelope_proc.get("pipelineProcedure") == "bacterial_ont_natural_envelope"
    assert envelope_proc.get("samplePrepProgram", "").endswith("sample_prep_nanopore.program.json")
    assert envelope_proc.get("lifecycleProgram", "").endswith(
        "bacterial_natural_envelope_study.program.json"
    )

    for valid_analyte in ("bacterial_isolate", "microbial_gdna"):
        validate_procedure_analyte(
            {
                "pipelineProcedure": "bacterial_ont_linear_motif",
                "regulatory": {"primary_analyte": valid_analyte},
            }
        )

    with pytest.raises(ValueError, match="expects regulatory.primary_analyte"):
        validate_procedure_analyte(
            {
                "pipelineProcedure": "bacterial_ont_linear_motif",
                "regulatory": {"primary_analyte": "cfdna"},
            }
        )

    ctx = seed_pipeline_scope_flags(
        {"libraryProtocol": "nanopore_native", "actionConfig": {}},
        action_config={},
    )
    assert ctx.get("libraryProtocol") == "nanopore_native"
    assert ctx.get("useNanopore") is True
    assert ctx.get("skipBasecall") is True
    assert ctx.get("skipAlign") is False
    assert ctx.get("alignmentMode") == "nanopore_linear"
    assert ctx.get("usePangenome") is False


def test_phase1_bacterial_configs_match_schemas() -> None:
    analyte_schema = _load_json(SCHEMAS_CONFIG / "analyte.schema.json")
    analyte = _load_json(DOMAIN / "analytes" / "bacterial_isolate.analyte.json")
    for req in analyte_schema["required"]:
        assert req in analyte
    assert analyte["molecular_class"] in analyte_schema["properties"]["molecular_class"]["enum"]
    cat_def = analyte_schema["$defs"]["analyteCatalog"]
    assert set(analyte["catalog"].keys()) >= set(cat_def["required"])
    assert set(analyte["catalog"].keys()) <= set(cat_def["properties"].keys())

    proc_schema = _load_json(SCHEMAS_CONFIG / "procedure.schema.json")
    proc = _load_json(
        DOMAIN / "profiles" / "procedures" / "bacterial_ont_linear_motif.procedure.json"
    )
    for req in proc_schema["required"]:
        assert req in proc
    assert proc["libraryProtocol"] in proc_schema["properties"]["libraryProtocol"]["enum"]
    assert isinstance(proc["useNanopore"], bool)
    assert isinstance(proc["skipBasecall"], bool)
    assert isinstance(proc["skipAlign"], bool)

    envelope_proc = _load_json(
        DOMAIN / "profiles" / "procedures" / "bacterial_ont_natural_envelope.procedure.json"
    )
    for req in proc_schema["required"]:
        assert req in envelope_proc
    assert envelope_proc["libraryProtocol"] == "nanopore_native"
    assert envelope_proc["lifecycleProgram"].endswith("bacterial_natural_envelope_study.program.json")

    site_schema = _load_json(SCHEMAS_CONFIG / "site_manifest.schema.json")
    site = _load_json(DOMAIN / "profiles" / "site_ecoli_k12_mg1655.example.json")
    allowed_ref_sel = set(site_schema["properties"]["reference_selection"]["properties"].keys())
    assert set(site["reference_selection"].keys()) <= allowed_ref_sel
    assert isinstance(site["reference_genome"]["fasta"], str)
    assert isinstance(site["annotation"]["gtf"], str)
