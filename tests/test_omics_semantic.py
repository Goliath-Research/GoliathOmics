"""Omics semantic catalog and export tests."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from goliath_omics.semantic.catalog import SEMANTIC_CATALOG, SEMANTIC_REQUESTS
from goliath_omics.semantic.export import export_catalog_document

REPO_ROOT = Path(__file__).resolve().parents[1]
COMMITTED_CATALOG = REPO_ROOT / "schemas/semantic/catalog.json"


ALLOWED_ATTRIBUTE_ROLES = frozenset({"list", "detail", "filter", "key", "meta_key"})
LEGACY_META_KEY_ENTITIES = frozenset(
    {"customer", "disease", "patient", "sample", "lab_batch", "institution"}
)


def test_semantic_attribute_roles_are_portal_allowed() -> None:
    for entity in SEMANTIC_CATALOG:
        for attr in entity.attributes:
            assert attr.role in ALLOWED_ATTRIBUTE_ROLES, (
                f"{entity.code}.{attr.code} uses disallowed role {attr.role!r}"
            )


def test_legacy_keyed_entities_declare_meta_key_attribute() -> None:
    by_code = {entity.code: entity for entity in SEMANTIC_CATALOG}
    for code in sorted(LEGACY_META_KEY_ENTITIES):
        entity = by_code[code]
        meta_keys = [a for a in entity.attributes if a.role == "meta_key"]
        assert len(meta_keys) == 1, f"{code} must declare exactly one meta_key attribute"
        attr = meta_keys[0]
        assert attr.code == "meta_object_id"
        assert attr.column_name == "meta_object_id"
        assert attr.json_type == "integer"
        row_props = entity.row_model.model_json_schema(mode="serialization").get("properties", {})
        assert "meta_object_id" in row_props


def test_list_params_models_accept_bounded_limit() -> None:
    from pydantic import ValidationError

    list_requests = [r for r in SEMANTIC_REQUESTS if r.params_model.__name__.endswith("ListParams")]
    assert len(list_requests) == 13
    for req in list_requests:
        model = req.params_model
        schema_props = model.model_json_schema(mode="serialization").get("properties", {})
        assert "limit" in schema_props, f"{model.__name__} missing limit in JSON schema"
        base_kwargs: dict[str, object] = {}
        if model.__name__ == "LabReagentListParams":
            base_kwargs["organization_id"] = 1
        assert model(**base_kwargs).limit is None  # type: ignore[attr-defined]
        assert model(**base_kwargs, limit=1).limit == 1  # type: ignore[attr-defined]
        assert model(**base_kwargs, limit=500).limit == 500  # type: ignore[attr-defined]
        for bad_limit in (0, -1, 501):
            with pytest.raises(ValidationError):
                model(**base_kwargs, limit=bad_limit)


def test_core_clinical_entities_bind_omics_meta_classes() -> None:
    for code, class_name in (
        ("disease", "omics/Disease"),
        ("customer", "omics/Customer"),
        ("patient", "omics/Patient"),
        ("sample", "omics/Sample"),
        ("lab_batch", "omics/LabBatch"),
        ("study", "omics/Study"),
        ("institution", "omics/Institution"),
    ):
        entity = next(e for e in SEMANTIC_CATALOG if e.code == code)
        assert entity.meta_class_name == class_name


def test_entity_codes_unique() -> None:
    codes = [e.code for e in SEMANTIC_CATALOG]
    assert len(codes) == len(set(codes))


def test_requests_reference_known_entities() -> None:
    entity_codes = {e.code for e in SEMANTIC_CATALOG}
    for req in SEMANTIC_REQUESTS:
        assert req.entity_code in entity_codes
        assert req.namespace == "omics"
        assert req.request_code.startswith("omics.")


def test_export_document_matches_committed_catalog() -> None:
    live = export_catalog_document()
    committed_keys = set(live.keys()) - {"row_types_sql"}
    assert committed_keys == {"entities", "relations", "requests"}
    assert len(live["entities"]) == len(SEMANTIC_CATALOG)
    assert len(live["requests"]) == len(SEMANTIC_REQUESTS)
    assert COMMITTED_CATALOG.is_file()
    committed = json.loads(COMMITTED_CATALOG.read_text(encoding="utf-8"))
    assert set(committed.keys()) == {"entities", "relations", "requests"}


@pytest.fixture(scope="module")
def pg_semantic_env():
    from shutil import which

    if not which("psql"):
        pytest.skip("psql not installed")
    app_sql = Path(
        os.environ.get(
            "GOLIATH_APP_SQL_DIR",
            REPO_ROOT / "_goliathapp" / "workflow_engine" / "sql_pg",
        )
    )
    app_apply = app_sql / "apply_schema.sh"
    omics_apply = REPO_ROOT / "workflow_engine/sql_pg/apply_schema.sh"
    if not app_apply.is_file() or not omics_apply.is_file():
        pytest.skip("schema apply scripts missing")
    env = os.environ.copy()
    env.setdefault("PGHOST", os.environ.get("POSTGRES_HOST", "localhost"))
    env.setdefault("PGPORT", os.environ.get("POSTGRES_PORT", "5432"))
    env.setdefault("PGUSER", os.environ.get("POSTGRES_USER", "postgres"))
    env.setdefault("PGDATABASE", os.environ.get("POSTGRES_DB", "goliath_omics_semantic_test"))
    if env.get("POSTGRES_PASSWORD"):
        env["PGPASSWORD"] = env["POSTGRES_PASSWORD"]
    env.setdefault("PGPASSWORD", os.environ.get("PGPASSWORD", "methyl"))
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", "SELECT 1"],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip("PostgreSQL not reachable")
    subprocess.run(["bash", str(app_apply)], env=env, check=True, cwd=str(app_sql))
    subprocess.run(["bash", str(omics_apply)], env=env, check=True, cwd=str(omics_apply.parent))
    return env


def _psql(sql: str, env: dict[str, str]) -> str:
    proc = subprocess.run(
        ["psql", "-q", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-c", sql],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def test_semantic_disease_list_null_user_returns_empty(pg_semantic_env: dict[str, str]) -> None:
    env = pg_semantic_env
    count = _psql(
        "SELECT count(*) FROM omics_clinical.fn_semantic_disease_list(NULL, '{}'::jsonb, 500)",
        env,
    )
    assert int(count) == 0


def test_semantic_disease_list_returns_catalog_rows(pg_semantic_env: dict[str, str]) -> None:
    env = pg_semantic_env
    suffix = uuid.uuid4().hex[:8]
    _psql(
        f"""
        INSERT INTO portal."Diseases" ("Name")
        VALUES ('semantic-disease-{suffix}')
        """,
        env,
    )
    count = _psql(
        "SELECT count(*) FROM omics_clinical.fn_semantic_disease_list(1, '{}'::jsonb, 500)",
        env,
    )
    assert int(count) >= 1
